"""Stdio MCP server for reddit-rail.

Exposes three tools (`reddit_ask`, `reddit_search`, `reddit_thread`) over
line-delimited JSON-RPC on stdin/stdout, sharing the CLI's SQLite cache.

    "mcpServers": {"reddit": {"command": "reddit", "args": ["mcp"]}}
"""

from __future__ import annotations

import json
import sqlite3
import sys
from typing import Any

from . import cache, config, formatters, providers, search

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
    providers.FetchError,
    OSError,
    sqlite3.Error,
    ValueError,
    TypeError,
    RuntimeError,
)


def _resolve_subs(subs: str | None) -> list[str]:
    return config.register_subs([subs]) if subs else config.default_subs(priority=True)


def tool_ask(
    question: str,
    subs: str | None = None,
    threads: int = 3,
    quotes: int = 5,
    comment_pool: int = 120,
) -> str:
    result = search.ask_question(
        _resolve_subs(subs),
        str(question),
        threads=int(threads),
        quotes=int(quotes),
        comment_pool=int(comment_pool),
        thread_age_h=72.0,
        offline=False,
        budget=12,
        deadline=90.0,
        window="all",
        fresh=6.0,
    )
    if not result["threads"]:
        return "No quotes found. The archive window may be shut; try again in a minute."
    return formatters.format_ask_md(result)


def tool_search(
    query: str,
    subs: str | None = None,
    limit: int = 15,
    window: str = "all",
) -> str:
    summary = search.collect_search(
        _resolve_subs(subs),
        [str(query)],
        live=True,
        budget=8,
        deadline=60.0,
        window=window,
        limit=int(limit),
    )
    text = formatters.format_search_md(summary, [str(query)])
    if summary["results"]:
        return text
    return text + "\n\nNo threads found. Try broader words, or name the subreddit."


def tool_thread(ref: str, limit: int = 60) -> str:
    pid = config.parse_ref(str(ref))
    if not pid:
        return f"Cannot parse a Reddit post id from {ref!r}."
    cached = cache.cached_thread(pid)
    if cached:
        return cached
    try:
        post = providers.arctic_post(pid)
    except providers.FetchError as err:
        return f"Fetch failed for {pid}: {err}"
    if not post:
        return f"{pid} is not in the archive (too new or deleted)."
    comments = providers.arctic_comments(pid)
    markdown = formatters.render_thread(post, comments, top=int(limit))
    cache.cache_thread(pid, markdown)
    return markdown


HANDLERS = {
    "reddit_ask": lambda args: tool_ask(
        args.get("question", ""),
        args.get("subs"),
        args.get("threads", 3),
        args.get("quotes", 5),
        args.get("comment_pool", 120),
    ),
    "reddit_search": lambda args: tool_search(
        args.get("query", ""),
        args.get("subs"),
        args.get("limit", 15),
        args.get("window", "all"),
    ),
    "reddit_thread": lambda args: tool_thread(args.get("ref", ""), args.get("limit", 60)),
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
            "serverInfo": {"name": "reddit-rail", "version": config.__version__},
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
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _rpc_error(rid, -32602, "invalid arguments")
    handler = HANDLERS.get(name) if isinstance(name, str) else None
    if not handler:
        return _rpc_error(rid, -32602, f"unknown tool: {name}")
    try:
        text = handler(arguments)
    except _TOOL_ERRORS as err:
        return _rpc_ok(
            rid,
            {
                "content": [{"type": "text", "text": f"{type(err).__name__}: {err}"}],
                "isError": True,
            },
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
