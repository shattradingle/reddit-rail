"""Stdio MCP server for reddit-rail.

Exposes three tools (`reddit_ask`, `reddit_search`, `reddit_thread`) over
line-delimited JSON-RPC on stdin/stdout, sharing the CLI's SQLite cache.

    "mcpServers": {"reddit": {"command": "reddit", "args": ["mcp"]}}
"""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
from typing import Any

from . import rail

PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "reddit_ask",
        "description": (
            "Ask Reddit a question. Searches the curated subreddits, opens the top "
            "threads, and returns the highest-scoring comments verbatim with their "
            "score and permalink. Use this when you want opinions or first-hand "
            "experience rather than links."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "What you want to know."},
                "subs": {
                    "type": "string",
                    "description": "Optional comma list, e.g. 'PostgreSQL,linux'.",
                },
                "threads": {"type": "integer", "default": 3},
                "quotes": {"type": "integer", "default": 5},
                "comment_pool": {"type": "integer", "default": 120},
            },
            "required": ["question"],
        },
    },
    {
        "name": "reddit_search",
        "description": (
            "Search Reddit threads by keyword across the curated subreddits "
            "(plus any named in `subs`). Returns title, subreddit, date, score, "
            "comment count and permalink."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "subs": {"type": "string", "description": "Optional comma list."},
                "limit": {"type": "integer", "default": 15},
                "window": {
                    "type": "string",
                    "enum": ["hour", "day", "week", "month", "year", "all"],
                    "default": "all",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "reddit_thread",
        "description": (
            "Read a whole Reddit thread: the post plus every comment, rendered as "
            "markdown with score and nesting. Accepts a permalink or a post id."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "Permalink or post id."},
                "limit": {"type": "integer", "default": 60},
            },
            "required": ["ref"],
        },
    },
]

_TOOL_ERRORS = (
    rail.FetchError,
    OSError,
    sqlite3.Error,
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
)


class _Args:
    """Attribute bag shaped like the argparse namespace the cmd_* functions take."""

    def __init__(self, **kw: Any) -> None:
        self.__dict__.update(kw)


def _capture(fn, **kw: Any) -> tuple[str, int]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = fn(_Args(**kw))
    return buf.getvalue().strip(), code


def tool_ask(
    question: str,
    subs: str | None = None,
    threads: int = 3,
    quotes: int = 5,
    comment_pool: int = 120,
) -> str:
    text, _ = _capture(
        rail.cmd_ask,
        question=str(question).split(),
        subs=subs,
        threads=int(threads),
        quotes=int(quotes),
        comment_pool=int(comment_pool),
        window="all",
        budget=12,
        deadline=90.0,
        fresh=6.0,
        thread_age_h=72.0,
        offline=False,
        json=False,
        out=None,
    )
    return text or "No quotes found. The archive window may be shut; try again in a minute."


def tool_search(
    query: str,
    subs: str | None = None,
    limit: int = 15,
    window: str = "all",
) -> str:
    subs_ = (
        rail.register_subs(str(subs).split(",")) if subs else rail.default_subs(priority=True)
    )
    s = rail.collect_search(
        subs_,
        [str(query)],
        live=True,
        budget=8,
        deadline=60.0,
        window=window,
        limit=int(limit),
    )
    lines = [f"## reddit: {query}", rail.search_line(s), ""]
    if not s["results"]:
        return "\n".join(lines + ["No threads found. Try broader words, or name the subreddit."])
    for r in s["results"]:
        lines.append(
            f"- **{r.get('title', '').strip()}** — r/{r.get('subreddit')} · "
            f"{rail.iso(r.get('created_utc'))} · {r.get('score', 0)}pts · "
            f"{r.get('num_comments', 0)}c"
        )
        lines.append(f"  {rail.url_of(r)}")
    return "\n".join(lines)


def tool_thread(ref: str, limit: int = 60) -> str:
    pid = rail.parse_ref(str(ref))
    if not pid:
        return f"Cannot parse a Reddit post id from {ref!r}."
    cached = rail.cached_thread(pid)
    if cached:
        return cached
    try:
        post = rail.arctic_post(pid)
    except rail.FetchError as e:
        return f"Fetch failed for {pid}: {e}"
    if not post:
        return f"{pid} is not in the archive (too new or deleted)."
    comments = rail.arctic_comments(pid)
    md = rail.render_thread(post, comments, top=int(limit))
    rail.cache_thread(pid, md)
    return md


HANDLERS = {
    "reddit_ask": lambda a: tool_ask(
        a.get("question", ""),
        a.get("subs"),
        a.get("threads", 3),
        a.get("quotes", 5),
        a.get("comment_pool", 120),
    ),
    "reddit_search": lambda a: tool_search(
        a.get("query", ""),
        a.get("subs"),
        a.get("limit", 15),
        a.get("window", "all"),
    ),
    "reddit_thread": lambda a: tool_thread(a.get("ref", ""), a.get("limit", 60)),
}


def _rpc_error(rid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _rpc_ok(rid: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _handle_initialize(_req: dict[str, Any], rid: Any) -> dict[str, Any]:
    return _rpc_ok(
        rid,
        {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "reddit-rail", "version": rail.__version__},
        },
    )


def _handle_ping(_req: dict[str, Any], rid: Any) -> dict[str, Any]:
    return _rpc_ok(rid, {})


def _handle_tools_list(_req: dict[str, Any], rid: Any) -> dict[str, Any]:
    return _rpc_ok(rid, {"tools": TOOLS})


def _handle_notification(_req: dict[str, Any], _rid: Any) -> None:
    return None


def _handle_tools_call(req: dict[str, Any], rid: Any) -> dict[str, Any]:
    params = req.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _rpc_error(rid, -32602, "invalid params")
    name = params.get("name")
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _rpc_error(rid, -32602, "invalid arguments")
    fn = HANDLERS.get(name)
    if not fn:
        return _rpc_error(rid, -32602, f"unknown tool: {name}")
    try:
        text = fn(args)
    except _TOOL_ERRORS as e:
        return _rpc_ok(
            rid,
            {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True},
        )
    return _rpc_ok(rid, {"content": [{"type": "text", "text": text}], "isError": False})


_METHOD_DISPATCH = {
    "initialize": _handle_initialize,
    "notifications/initialized": _handle_notification,
    "notifications/cancelled": _handle_notification,
    "ping": _handle_ping,
    "tools/list": _handle_tools_list,
    "tools/call": _handle_tools_call,
}


def handle(req: Any) -> dict[str, Any] | None:
    """One JSON-RPC request in, one response dict (or None for a notification) out."""
    if not isinstance(req, dict):
        return _rpc_error(None, -32600, "invalid request")
    method = req.get("method")
    rid = req.get("id")
    if not isinstance(method, str) or not method:
        return _rpc_error(rid, -32600, "invalid request")
    handler = _METHOD_DISPATCH.get(method)
    if handler is None:
        return _rpc_error(rid, -32601, f"method not found: {method}")
    return handler(req, rid)


def serve(stdin=None, stdout=None) -> int:
    fin = stdin or sys.stdin
    fout = stdout or sys.stdout
    for line in fin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            fout.write(json.dumps(_rpc_error(None, -32700, "parse error")) + "\n")
            fout.flush()
            continue
        resp = handle(req)
        if resp is not None:
            fout.write(json.dumps(resp) + "\n")
            fout.flush()
    return 0
