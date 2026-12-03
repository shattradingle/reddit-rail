"""Ranking, the shared search pipeline, quote selection, and question answering."""

from __future__ import annotations

import html
import math
import re
import time
from typing import Any

from . import cache, config, providers

NOISE = ("[removed]", "[deleted]")
BOT_PREFIXES = ("automoderator", "bot")
PROMO_MARKERS = (
    "you may be interested",
    "join our",
    "check out r/",
    "discord.gg",
    "follow me",
    "my youtube",
    "subscribe",
)
WINDOW_SECONDS = {
    "hour": 3600,
    "day": 86400,
    "week": 604800,
    "month": 2592000,
    "year": 31536000,
}


def rank(
    rows: list[dict[str, Any]],
    query: str,
    window: str | None = None,
    limit: int = 40,
) -> list[dict[str, Any]]:
    toks = config.tokens(query)
    cutoff = 0
    if window and window != "all":
        cutoff = config.now_utc() - WINDOW_SECONDS.get(window, 0)
    scored: list[tuple[float, dict[str, Any]]] = []
    seen: set[Any] = set()
    for row in rows:
        pid = row.get("id")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        created = config.to_int(row.get("created_utc"))
        if cutoff and created and created < cutoff:
            continue
        title = (row.get("title") or "").lower()
        body = (row.get("selftext") or "").lower()
        hits = sum(3 * title.count(tok) + body.count(tok) for tok in toks)
        if toks and hits == 0:
            continue
        score = (
            2.0 * hits
            + 1.5 * math.log10(1 + config.to_int(row.get("num_comments")))
            + 1.0 * math.log10(1 + max(0, config.to_int(row.get("score"))))
        )
        scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], -config.to_int(pair[1].get("created_utc"))))
    return [row for _, row in scored[:limit]]


def _top_up(
    sub: str, query: str, window: str
) -> tuple[list[dict[str, Any]] | None, providers.FetchError | None]:
    """Fetch one sub live, falling back to RSS when the archive refuses."""
    try:
        rows = providers.arctic_posts(sub, query, limit=100)
    except providers.FetchError as arctic_err:
        try:
            rows = providers.rss_search(sub, query, window)
        except providers.FetchError:
            return None, arctic_err
    cache.cache_posts(rows)
    cache.mark_seen(sub)
    return rows, None


def collect_search(
    subs: list[str],
    queries: str | list[str],
    *,
    live: bool = True,
    budget: int = 12,
    deadline: float = 60.0,
    window: str = "all",
    limit: int = 40,
    fresh: float = 6.0,
    quiet: bool = False,
) -> dict[str, Any]:
    """Answer from the local corpus first, then optionally top up inside a budget."""
    started = time.time()
    words = [queries] if isinstance(queries, str) else list(queries)
    query = " ".join(words)
    all_rows: list[dict[str, Any]] = []
    for sub in subs:
        all_rows.extend(cache.cached_posts_for(sub, query))

    fetched, failed, spent = 0, [], 0
    if live:
        for sub in subs:
            if spent >= budget or time.time() - started > deadline:
                break
            age = cache.seen_age_h(sub)
            if age is not None and age < fresh:
                continue
            spent += 1
            rows, error = _top_up(sub, query, window)
            if error is not None:
                failed.append(sub)
                if error.code in (422, 429):
                    break
                continue
            fetched += 1
            all_rows.extend(rows or [])

    picked = rank(all_rows, query, window, limit)
    ages = [age for age in (cache.seen_age_h(sub) for sub in subs) if age is not None]
    if not quiet and failed:
        config.log(f"reddit: throttled/failed: {', '.join(failed[:8])}")
    return {
        "query": words,
        "subs": subs,
        "results": picked,
        "failed": failed,
        "candidates": len(all_rows),
        "fetched": fetched,
        "requests": spent,
        "seconds": round(time.time() - started, 1),
        "corpus_freshness_h": round(min(ages), 1) if ages else None,
        "providers": providers.HEALTH.summary(),
    }


def clean_comment(body: str) -> str:
    """Comment markdown to one plain sentence, with the author's words kept."""
    body = html.unescape(body or "")
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body)
    body = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)
    body = re.sub(r"https?://\S+", "", body)
    body = re.sub(r"^>.*$", "", body, flags=re.MULTILINE)
    body = re.sub(r"[*_`#>]+", "", body)
    return re.sub(r"\s+", " ", body).strip()


def is_bot(author: str) -> bool:
    lowered = (author or "").lower()
    return lowered.startswith(BOT_PREFIXES) or lowered.endswith("bot")


def pick_quotes(
    comments: list[dict[str, Any]],
    count: int,
    min_len: int = 110,
    max_len: int = 900,
) -> list[dict[str, Any]]:
    """Top comments by score, cleaned, length-bounded, with bots and promos dropped."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for comment in sorted(comments, key=lambda c: -config.to_int(c.get("score"))):
        body = comment.get("body") or ""
        if not body or body.strip() in NOISE or is_bot(comment.get("author") or ""):
            continue
        text = clean_comment(body)
        if not min_len <= len(text) <= max_len or len(text.split()) < 15:
            continue
        lowered = text.lower()
        if any(marker in lowered for marker in PROMO_MARKERS):
            continue
        key = text[:90].lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "text": text,
                "author": comment.get("author") or "?",
                "score": config.to_int(comment.get("score")),
                "created": config.iso(comment.get("created_utc")),
                "id": comment.get("id"),
            }
        )
        if len(out) >= count:
            break
    return out


def comment_pages(comment_pool: int, per_page: int = 100) -> int:
    """Convert a requested comment pool into archive page requests."""
    return max(1, math.ceil(max(1, int(comment_pool)) / per_page))


def ask_question(
    subs: list[str],
    question: str,
    *,
    threads: int = 3,
    quotes: int = 5,
    comment_pool: int = 120,
    thread_age_h: float = 72.0,
    offline: bool = False,
    budget: int = 12,
    deadline: float = 90.0,
    window: str = "all",
    fresh: float = 6.0,
) -> dict[str, Any]:
    """Search, open top threads, and return verbatim quotes with their links."""
    started = time.time()
    summary = collect_search(
        subs,
        [question],
        live=not offline,
        budget=budget,
        deadline=deadline,
        window=window,
        limit=max(threads * 3, threads),
        fresh=fresh,
        quiet=True,
    )
    built: list[dict[str, Any]] = []
    failed = list(summary["failed"])
    pages = comment_pages(comment_pool)
    for result in summary["results"][:threads]:
        pid = result.get("id")
        if not pid:
            continue
        if time.time() - started > deadline:
            failed.append("deadline reached")
            break
        comments = cache.cached_comments(pid, max_age_h=thread_age_h)
        if comments is None:
            if offline:
                failed.append(f"{pid}(not cached)")
                continue
            config.log(f"reddit ask: opening {pid} ...")
            try:
                comments = providers.arctic_comments(pid, max_pages=pages)
            except providers.FetchError as err:
                failed.append(f"{pid}({err.code or '?'})")
                continue
            cache.cache_comments(pid, comments)
        quotes_found = pick_quotes(comments, quotes)
        if not quotes_found:
            continue
        built.append(
            {
                "title": html.unescape(result.get("title") or ""),
                "url": config.url_of(result),
                "subreddit": result.get("subreddit") or "?",
                "created": config.iso(result.get("created_utc")),
                "score": config.to_int(result.get("score")),
                "num_comments": config.to_int(result.get("num_comments")),
                "quotes": quotes_found,
            }
        )
    total_comments = sum(thread["num_comments"] for thread in built)
    quote_count = sum(len(thread["quotes"]) for thread in built)
    return {
        "question": question,
        "subs": subs,
        "threads": built,
        "failed": failed,
        "seconds": round(time.time() - started, 1),
        "fetched": summary["fetched"],
        "coverage": {
            "threads": len(built),
            "comments": total_comments,
            "quotes": quote_count,
        },
    }
