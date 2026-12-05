"""Unsolved pain-point finder with word-boundary filtering and Arctic Shift verification."""

from __future__ import annotations

import re
from typing import Any

from . import config, providers

PAIN_DEFAULT_SUBS = [
    "smallbusiness",
    "excel",
    "googlesheets",
    "Automate",
    "n8n",
    "PowerAutomate",
    "3PL",
    "shopify",
    "sysadmin",
    "learnpython",
]

BOT_AUTHORS = frozenset(
    {
        "automoderator",
        "remindmebot",
        "bot",
        "sneakpeekbot",
        "wikibot",
        "totesmessenger",
    }
)

DENY_FLAIRS = frozenset(
    {
        "solved",
        "resolved",
        "answered",
        "closed",
        "discussion",
        "showcase",
        "meme",
        "meta",
        "self-promotion",
        "tutorial",
        "resource",
    }
)

_PAIN_RE = re.compile(
    r"\b("
    r"help|how do i|how to|anyone know|stuck|broken|error|issue|problem|"
    r"manual|tedious|automate|automation|script|workflow|need a|looking for|"
    r"struggling|frustrating|workaround|fix|cannot|can't|won't|doesn't work|"
    r"api|csv|excel|spreadsheet|invoice|sync|export|import|scrape"
    r")\b",
    re.IGNORECASE,
)

_PROMO_RE = re.compile(
    r"\b("
    r"i built|we built|check out my|my tool|my app|my saas|launch|launched|"
    r"promo|discount|affiliate|for hire|hiring|dm me|free trial"
    r")\b",
    re.IGNORECASE,
)

_SOLVED_RE = re.compile(
    r"\b("
    r"solved|resolved|figured it out|nevermind|nvm|thank you|thanks|"
    r"that worked|solution verified|edit:\s*solved"
    r")\b",
    re.IGNORECASE,
)

_AUTOMOD_REMOVAL_RE = re.compile(
    r"\b(has been removed|automatically removed|violates)\b",
    re.IGNORECASE,
)


def is_bot_or_mod(author: str) -> bool:
    """Return True if the author is a known bot, ends with 'bot', or is a modteam account."""
    low = (author or "").strip().lower()
    if not low or low in BOT_AUTHORS:
        return True
    return low.endswith("bot") or "modteam" in low


def is_deleted_or_removed(post: dict[str, Any]) -> bool:
    """Return True if the post is deleted, removed, or not indexable."""
    if post.get("is_robot_indexable") is False:
        return True
    author = (post.get("author") or "").strip()
    if author in ("", "[deleted]", "[removed]"):
        return True
    if post.get("removed_by_category") or post.get("removed_by") or post.get("banned_by"):
        return True
    selftext = (post.get("selftext") or "").strip()
    return selftext in ("", "[removed]", "[deleted]")


_DENY_FLAIR_RE = re.compile(
    r"\b(" + "|".join(re.escape(f) for f in sorted(DENY_FLAIRS)) + r")\b",
    re.IGNORECASE,
)


def has_deny_flair(post: dict[str, Any]) -> bool:
    """Return True if link_flair_text indicates a solved, showcase, or non-pain thread."""
    flair = (post.get("link_flair_text") or "").strip()
    if not flair:
        return False
    return bool(_DENY_FLAIR_RE.search(flair))


def pain_score(post: dict[str, Any], age_hours: float) -> float:
    """Score a candidate post by pain-marker density, question intent, recency, and low replies."""
    text = f"{post.get('title', '')} {post.get('selftext', '')}"
    matches = len(set(m.lower() for m in _PAIN_RE.findall(text)))
    if matches == 0:
        return 0.0
    score = float(matches) * 1.5
    if "?" in (post.get("title") or ""):
        score += 1.0
    if age_hours <= 6.0:
        score += 1.5
    elif age_hours <= 24.0:
        score += 0.75
    num_comments = int(post.get("num_comments") or 0)
    if num_comments == 0:
        score += 1.5
    elif num_comments <= 2:
        score += 0.5
    upvotes = int(post.get("score") or 0)
    if upvotes > 1:
        score += min(upvotes * 0.1, 1.5)
    return round(score, 2)


def _flatten_comments(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten nested /comments/tree replies into a single list."""
    flat: list[dict[str, Any]] = []
    stack = list(nodes)
    while stack:
        node = stack.pop(0)
        if isinstance(node, dict):
            flat.append(node)
            replies = node.get("replies")
            if isinstance(replies, list):
                stack.extend(replies)
    return flat


def _verify_candidate(post: dict[str, Any], max_comments: int) -> tuple[bool, int]:
    """Verify via /comments/tree that the post has no mod removal, no solve, and <= max_comments."""
    pid = str(post.get("id") or "")
    if not pid:
        return False, 0
    try:
        raw_tree = providers.arctic_comments_tree(pid)
    except providers.FetchError:
        raw_tree = providers.arctic_comments(pid, max_pages=1, per_page=50)
    comments = _flatten_comments(raw_tree)
    real_comments = 0
    for cmt in comments:
        author = str(cmt.get("author") or "")
        body = str(cmt.get("body") or "")
        if "modteam" in author.lower():
            return False, real_comments
        if author.lower() == "automoderator" and _AUTOMOD_REMOVAL_RE.search(body):
            return False, real_comments
        if is_bot_or_mod(author):
            continue
        if body.strip() in ("[deleted]", "[removed]"):
            continue
        if _SOLVED_RE.search(body):
            return False, real_comments
        real_comments += 1
    if real_comments > max_comments:
        return False, real_comments
    return True, real_comments


def find_unsolved_pain(
    subs: list[str] | None = None,
    hours: float = 48.0,
    limit: int = 15,
    max_comments: int = 2,
) -> list[dict[str, Any]]:
    """Find recent, unsolved, non-promo pain posts, verified via /posts/ids & /comments/tree."""
    target_subs = subs or PAIN_DEFAULT_SUBS
    now = config.now_utc()
    max_age_sec = hours * 3600.0
    candidates: list[dict[str, Any]] = []

    for sub in target_subs:
        try:
            rows = providers.arctic_posts(sub, query="", limit=50, sort="desc")
        except providers.FetchError:
            continue
        for post in rows:
            created = int(post.get("created_utc") or 0)
            if created <= 0 or (now - created) > max_age_sec:
                continue
            if is_deleted_or_removed(post) or has_deny_flair(post):
                continue
            text = f"{post.get('title', '')} {post.get('selftext', '')}"
            if _PROMO_RE.search(text) or _SOLVED_RE.search(text):
                continue
            age_h = (now - created) / 3600.0
            sc = pain_score(post, age_h)
            if sc <= 0.0:
                continue
            item = dict(post)
            item["pain_score"] = sc
            item["age_hours"] = round(age_h, 1)
            candidates.append(item)

    candidates.sort(key=lambda r: r["pain_score"], reverse=True)
    shortlist = candidates[: limit * 2]
    if not shortlist:
        return []

    # Refresh post metadata via /posts/ids
    ids = [str(p["id"]) for p in shortlist if p.get("id")]
    try:
        refreshed = {str(p["id"]): p for p in providers.arctic_posts_by_ids(ids) if p.get("id")}
    except providers.FetchError:
        refreshed = {}

    results: list[dict[str, Any]] = []
    for item in shortlist:
        pid = str(item.get("id") or "")
        live_post = refreshed.get(pid, item)
        if is_deleted_or_removed(live_post) or has_deny_flair(live_post):
            continue
        ok, real_comments = _verify_candidate(live_post, max_comments=max_comments)
        if not ok:
            continue
        item["verified_comments"] = real_comments
        results.append(item)
        if len(results) >= limit:
            break
    return results
