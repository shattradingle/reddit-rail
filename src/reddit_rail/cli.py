"""Command-line entry point: argument parsing and dispatch."""

from __future__ import annotations

import argparse
from typing import Any

from . import cache, config, providers
from .commands import (
    cmd_ask,
    cmd_mcp,
    cmd_pain,
    cmd_probe,
    cmd_search,
    cmd_status,
    cmd_sub,
    cmd_subs,
    cmd_thread,
    cmd_warm,
)

WINDOW_CHOICES = ["hour", "day", "week", "month", "year", "all"]


def _add_search_parser(sub: Any) -> None:
    parser = sub.add_parser("search", help="keyword search across the curated subs")
    parser.add_argument("query", nargs="+")
    parser.add_argument("--subs", help="comma list, overrides the curated list")
    parser.add_argument("--window", default="all", choices=WINDOW_CHOICES)
    parser.add_argument("--limit", type=int, default=40)
    parser.add_argument("--all-subs", action="store_true", help="use the full list")
    parser.add_argument("--budget", type=int, default=24, help="max network requests")
    parser.add_argument("--offline", action="store_true", help="answer from the local corpus only")
    parser.add_argument("--fresh", type=float, default=6.0, help="skip caches younger than N hours")
    parser.add_argument("--deadline", type=float, default=150.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out")
    parser.set_defaults(fn=cmd_search)


def _add_thread_parser(sub: Any) -> None:
    parser = sub.add_parser("thread", help="a whole thread: post plus comments")
    parser.add_argument("ref", help="url or post id")
    parser.add_argument("--limit", type=int, default=60, help="top N comments")
    parser.add_argument("--refresh", action="store_true", help="ignore the cache")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out")
    parser.set_defaults(fn=cmd_thread)


def _add_sub_parser(sub: Any) -> None:
    parser = sub.add_parser("sub", help="recent posts in one subreddit")
    parser.add_argument("sub")
    parser.add_argument("--limit", type=int, default=25)
    parser.add_argument("--sort", default="desc", choices=["desc", "asc"])
    parser.add_argument("--json", action="store_true")
    parser.set_defaults(fn=cmd_sub)


def _add_warm_parser(sub: Any) -> None:
    parser = sub.add_parser("warm", help="fetch the stalest subs into the local corpus")
    parser.add_argument("--subs", help="comma list (default: the full list)")
    parser.add_argument("--budget", type=int, default=4, help="max requests")
    parser.add_argument("--deadline", type=float, default=180.0)
    parser.set_defaults(fn=cmd_warm)


def _add_ask_parser(sub: Any) -> None:
    parser = sub.add_parser("ask", help="a question in, real answers with links out")
    parser.add_argument("question", nargs="+")
    parser.add_argument("--subs", help="comma list, overrides the curated list")
    parser.add_argument("--threads", type=int, default=3, help="threads to open")
    parser.add_argument("--quotes", type=int, default=5, help="quotes per thread")
    parser.add_argument(
        "--comment-pool",
        type=int,
        default=120,
        help="comments paged per thread before picking",
    )
    parser.add_argument("--window", default="all", choices=WINDOW_CHOICES)
    parser.add_argument("--budget", type=int, default=12, help="max search requests")
    parser.add_argument("--deadline", type=float, default=90.0)
    parser.add_argument("--fresh", type=float, default=6.0)
    parser.add_argument("--thread-age-h", type=float, default=72.0)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out")
    parser.set_defaults(fn=cmd_ask)


def _add_pain_parser(sub: Any) -> None:
    parser = sub.add_parser("pain", help="find recent, unsolved pain posts")
    parser.add_argument("--subs", help="comma list, overrides default pain subs")
    parser.add_argument("--hours", type=float, default=48.0, help="max post age in hours")
    parser.add_argument("--limit", type=int, default=15, help="max posts to return")
    parser.add_argument("--max-comments", type=int, default=2, help="max non-bot comments")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out")
    parser.set_defaults(fn=cmd_pain)


def _add_utility_parsers(sub: Any) -> None:
    mcp_parser = sub.add_parser("mcp", help="stdio MCP server")
    mcp_parser.set_defaults(fn=cmd_mcp)
    probe_parser = sub.add_parser("probe", help="health check every provider")
    probe_parser.set_defaults(fn=cmd_probe)
    status_parser = sub.add_parser("status", help="last run as recorded")
    status_parser.set_defaults(fn=cmd_status)
    subs_parser = sub.add_parser("subs", help="show or extend the fan-out list")
    subs_parser.add_argument("--add", action="append")
    subs_parser.add_argument("--reset", action="store_true")
    subs_parser.set_defaults(fn=cmd_subs)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="reddit", description="Reddit research rail (no login, no API key)."
    )
    parser.add_argument("--version", action="version", version=f"reddit-rail {config.__version__}")
    sub = parser.add_subparsers(dest="cmd")
    _add_search_parser(sub)
    _add_thread_parser(sub)
    _add_sub_parser(sub)
    _add_warm_parser(sub)
    _add_ask_parser(sub)
    _add_pain_parser(sub)
    _add_utility_parsers(sub)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "fn", None):
        parser.print_help()
        return 2
    try:
        return args.fn(args)
    except providers.FetchError as err:
        config.log(f"reddit: provider failure: {err}")
        cache.write_status(args.cmd, False, str(err))
        return 2
    except KeyboardInterrupt:
        return 130
    finally:
        providers.DEADLINE[0] = 0.0
