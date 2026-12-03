"""Markdown renderers shared by the CLI and MCP server."""

from __future__ import annotations

import html
import re
from typing import Any

from . import config


def search_line(summary: dict[str, Any]) -> str:
    """Header metadata line printed at the top of search output."""
    subs = summary["subs"]
    freshness = summary["corpus_freshness_h"]
    seen = "corpus cold" if freshness is None else f"corpus {freshness}h"
    provider_text = (
        ", ".join(
            f"{name}({entry['ok']}ok/{entry['fail']}fail)"
            for name, entry in summary["providers"].items()
        )
        or "local cache"
    )
    return (
        f"_{len(summary['results'])} threads · {len(subs)} subs · {seen} · "
        f"{summary['candidates']} candidate posts · {summary['fetched']} live fetches · "
        f"{summary['seconds']}s · {provider_text}_"
    )


def format_search_md(summary: dict[str, Any], queries: list[str]) -> str:
    buf = [f"## reddit: {', '.join(queries)}", search_line(summary)]
    if summary["failed"]:
        buf.append(f"_throttled: {', '.join(summary['failed'][:8])}_")
    if not summary["candidates"]:
        buf.extend(
            [
                "",
                (
                    "_nothing cached for these subs yet - run without `--offline`, "
                    "or run `reddit warm` to fill the corpus_"
                ),
                (
                    "_another subreddit? name it with `--subs`: "
                    '`reddit search "q" --subs name` - unknown subs register themselves_'
                ),
            ]
        )
    buf.append("")
    for row in summary["results"]:
        body = re.sub(r"\s+", " ", (row.get("selftext") or "")).strip()[:220]
        via_rss = row.get("_via") == "rss"
        when = "date n/a" if via_rss else config.iso(row.get("created_utc"))
        points = "?" if via_rss else row.get("score", 0)
        comments = "?" if via_rss else row.get("num_comments", 0)
        tag = " · via rss (no metadata)" if via_rss else ""
        buf.append(
            f"- **{row.get('title', '').strip()}** · r/{row.get('subreddit')} "
            f"· {when} · {points}pts · {comments}c{tag}"
        )
        buf.append(f"  {config.url_of(row)}")
        if body:
            buf.append(f"  > {body}")
    return "\n".join(buf)


def format_ask_md(result: dict[str, Any]) -> str:
    coverage = result["coverage"]
    buf = [
        f"## ask: {result['question']}",
        (
            f"_{coverage['threads']} threads · {coverage['comments']} comments · "
            f"{coverage['quotes']} quotes · {len(result['subs'])} subs · "
            f"{result['fetched']} live fetches · {result['seconds']}s_"
        ),
    ]
    if result["failed"]:
        buf.append(f"_skipped: {', '.join(result['failed'][:8])}_")
    if not result["threads"]:
        buf.extend(
            [
                "",
                (
                    "_no quotes yet - the archive window may be shut. "
                    "Try again in a minute, or run `reddit warm` first._"
                ),
            ]
        )
    for index, thread in enumerate(result["threads"], 1):
        buf.extend(
            [
                "",
                (
                    f"### {index}. {thread['title']} - r/{thread['subreddit']} "
                    f"· {thread['created']} · {thread['score']}pts · "
                    f"{thread['num_comments']} comments"
                ),
                thread["url"],
            ]
        )
        for quote in thread["quotes"]:
            buf.extend(["", f"> [{quote['score']}pts] u/{quote['author']}: {quote['text']}"])
    return "\n".join(buf)


def _comment_depths(comments: list[dict[str, Any]]) -> dict[Any, int]:
    by_id = {comment.get("id"): comment for comment in comments}
    cache: dict[Any, int] = {}
    for comment in comments:
        cid = comment.get("id")
        if cid in cache:
            continue
        depth = 0
        parent = comment.get("parent_id") or ""
        while parent.startswith("t1_") and depth < 8:
            parent_id = parent[3:]
            if parent_id not in by_id:
                break
            depth += 1
            parent = by_id[parent_id].get("parent_id") or ""
        cache[cid] = min(depth, 4)
    return cache


def render_thread(post: dict[str, Any], comments: list[dict[str, Any]], top: int = 60) -> str:
    sub = post.get("subreddit", "?")
    title = html.unescape(post.get("title") or "")
    meta = (
        f"r/{sub} · u/{post.get('author', '?')} · {config.iso(post.get('created_utc'))} "
        f"· {post.get('score', 0)}pts · {post.get('num_comments', 0)} comments"
    )
    lines = [f"# {title}", "", meta, config.url_of(post), ""]
    body = (post.get("selftext") or "").strip()
    if body and body not in ("[removed]", "[deleted]"):
        lines.extend([body, ""])
    depths = _comment_depths(comments)
    shown = sorted(comments, key=lambda item: -config.to_int(item.get("score")))[:top]
    lines.extend([f"## comments - top {len(shown)} of {len(comments)}", ""])
    for comment in shown:
        comment_body = (comment.get("body") or "").strip()
        if not comment_body or comment_body in ("[removed]", "[deleted]"):
            continue
        indent = "  " * depths.get(comment.get("id"), 0)
        clean = re.sub(r"\n{3,}", "\n\n", comment_body)
        quoted = "\n".join(f"{indent}> {line}" for line in clean.splitlines())
        header = (
            f"{indent}**u/{comment.get('author', '?')}** ({comment.get('score', 0)}pts) "
            f"[{config.iso(comment.get('created_utc'))}]"
        )
        lines.extend([header, quoted, ""])
    return "\n".join(lines)


def format_sub_md(sub: str, sort: str, rows: list[dict[str, Any]], limit: int) -> str:
    lines = [f"## r/{sub} - {sort}, {len(rows)} posts", ""]
    for row in rows[:limit]:
        title = html.unescape(row.get("title") or "")
        lines.append(
            f"- {config.iso(row.get('created_utc'))} · {row.get('score', 0)}pts · "
            f"{row.get('num_comments', 0)}c · **{title}**"
        )
        lines.append(f"  {config.url_of(row)}")
    return "\n".join(lines)
