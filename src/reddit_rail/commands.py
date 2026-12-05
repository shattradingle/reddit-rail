"""Command implementations for the reddit-rail CLI."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

from . import cache, config, formatters, pain, providers, search


def cmd_search(args: argparse.Namespace) -> int:
    providers.set_deadline(args.deadline)
    queries = args.query or []
    if not queries:
        config.log("reddit search: need a query")
        return 2
    subs = config.select_subs(args)
    summary = search.collect_search(
        subs,
        queries,
        live=not args.offline,
        budget=args.budget,
        deadline=args.deadline,
        window=args.window,
        limit=args.limit,
        fresh=args.fresh,
    )
    picked = summary["results"]
    out = (
        json.dumps(summary, indent=1)
        if args.json
        else formatters.format_search_md(summary, queries)
    )
    print(out)
    cache.write_status(
        "search",
        bool(picked),
        f"{len(picked)} hits over {len(subs)} subs, {summary['fetched']} live fetches",
    )
    if args.out:
        config.atomic_write(Path(args.out), out + "\n")
    return 0 if picked else 1


def cmd_thread(args: argparse.Namespace) -> int:
    pid = config.parse_ref(args.ref)
    if not pid:
        config.log(f"reddit thread: cannot parse a thread id from {args.ref!r}")
        return 2
    if not args.refresh:
        cached = cache.cached_thread(pid)
        if cached:
            sys.stdout.write(cached if cached.endswith("\n") else cached + "\n")
            cache.write_status("thread", True, f"{pid} from cache")
            return 0
    try:
        post = providers.arctic_post(pid)
    except providers.FetchError as err:
        config.log(f"reddit thread: post {pid} failed: {err}")
        cache.write_status("thread", False, f"{pid}: {err}")
        return 2
    if not post:
        config.log(f"reddit thread: {pid} not in the archive (too new or deleted)")
        cache.write_status("thread", False, f"{pid} not archived")
        return 1
    comments = cache.cached_comments(pid)
    if comments is None:
        comments = providers.arctic_comments(pid)
        cache.cache_comments(pid, comments)
    markdown = formatters.render_thread(post, comments, top=args.limit)
    cache.cache_thread(pid, markdown)
    if args.json:
        print(
            json.dumps(
                {
                    "id": pid,
                    "post": post,
                    "comments": comments,
                    "count": len(comments),
                    "markdown": markdown,
                },
                indent=1,
            )
        )
    else:
        print(markdown)
    cache.write_status("thread", True, f"{pid}: {len(comments)} comments")
    if args.out:
        config.atomic_write(Path(args.out), markdown)
    return 0


def cmd_sub(args: argparse.Namespace) -> int:
    sub = config.normalise_sub(args.sub)
    rows = providers.arctic_posts(sub, "", limit=args.limit, sort=args.sort)
    cache.cache_posts(rows)
    if args.json:
        print(
            json.dumps(
                {"subreddit": sub, "sort": args.sort, "count": len(rows), "posts": rows},
                indent=1,
            )
        )
    else:
        print(formatters.format_sub_md(sub, args.sort, rows, args.limit))
    cache.write_status("sub", bool(rows), f"r/{sub} {len(rows)} posts")
    return 0 if rows else 1


def cmd_warm(args: argparse.Namespace) -> int:
    providers.set_deadline(args.deadline)
    subs = config.register_subs([args.subs]) if args.subs else config.default_subs()
    order = sorted(subs, key=lambda sub: cache.seen_age_h(sub) or 1e9, reverse=True)
    done: list[tuple[str, int]] = []
    failed: list[str] = []
    spent = 0
    started = time.time()
    for sub in order:
        if spent >= args.budget or time.time() - started > args.deadline:
            break
        spent += 1
        try:
            rows = providers.arctic_posts(sub, "", limit=100)
        except providers.FetchError as err:
            failed.append(f"{sub}({err.code or '?'})")
            if err.code in (422, 429):
                break
            continue
        cache.cache_posts(rows)
        cache.mark_seen(sub)
        done.append((sub, len(rows)))
    for sub, count in done:
        print(f"  r/{sub:<22} {count:>3} posts")
    if failed:
        print(f"  throttled/failed: {', '.join(failed)}")
    total = sum(count for _, count in done)
    print(
        f"warmed {len(done)}/{len(order)} subs, {total} posts, "
        f"{spent} requests, {time.time() - started:.1f}s"
    )
    try:
        removed = cache.prune()
        stats = cache.corpus_stats()
        suffix = f" (pruned {removed})" if removed else ""
        print(f"corpus: {stats['posts']} posts at {stats['path']}{suffix}")
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: prune/corpus stats failed: {err}")
    cache.write_status("warm", bool(done), f"{len(done)} subs, {total} posts, {spent} requests")
    return 0 if done else 2


def cmd_ask(args: argparse.Namespace) -> int:
    providers.set_deadline(args.deadline)
    subs = config.register_subs([args.subs]) if args.subs else config.default_subs(priority=True)
    result = search.ask_question(
        subs,
        " ".join(args.question),
        threads=args.threads,
        quotes=args.quotes,
        comment_pool=args.comment_pool,
        thread_age_h=args.thread_age_h,
        offline=args.offline,
        budget=args.budget,
        deadline=args.deadline,
        window=args.window,
        fresh=args.fresh,
    )
    out = json.dumps(result, indent=1) if args.json else formatters.format_ask_md(result)
    print(out)
    coverage = result["coverage"]
    cache.write_status(
        "ask",
        bool(result["threads"]),
        f"{coverage['threads']} threads, {coverage['quotes']} quotes",
    )
    if args.out:
        config.atomic_write(Path(args.out), out + "\n")
    return 0 if result["threads"] else 1


def cmd_pain(args: argparse.Namespace) -> int:
    subs = [s.strip() for s in args.subs.split(",") if s.strip()] if args.subs else None
    rows = pain.find_unsolved_pain(
        subs=subs,
        hours=args.hours,
        limit=args.limit,
        max_comments=args.max_comments,
    )
    if args.json:
        out = json.dumps({"count": len(rows), "posts": rows}, indent=2)
    elif not rows:
        out = "no unsolved pain posts found."
    else:
        lines = []
        for r in rows:
            sub = r.get("subreddit", "?")
            sc = r.get("pain_score", 0)
            age = r.get("age_hours", 0)
            cmts = r.get("verified_comments", r.get("num_comments", 0))
            title = (r.get("title") or "").strip()
            pid = r.get("id", "")
            lines.append(
                f"[{sc}] r/{sub} ({age}h, {cmts}c) {title} -> https://reddit.com/comments/{pid}"
            )
        out = "\n".join(lines)
    print(out)
    if args.out:
        config.atomic_write(Path(args.out), out + "\n")
    return 0 if rows else 1


def cmd_probe(_args: argparse.Namespace) -> int:
    checks = [
        ("arctic-shift", lambda: providers.arctic_post(config.PROBE_POST_ID)),
    ]
    results = [providers.probe_one(name, check) for name, check in checks]
    print(f"{'provider':<14} {'status':<6} detail")
    for name, ok, detail in results:
        print(f"{name:<14} {'UP' if ok else 'DOWN':<6} {detail}")
    core = results[0][1]
    print(
        f"\nrail: {'VIABLE' if core else 'BROKEN'} - "
        f"{len(config.default_subs())} subs in the fan-out list, cache at {config.CACHE_DIR}"
    )
    if not core:
        print("arctic-shift is down. Try again in a few minutes.")
    cache.write_status(
        "probe",
        core,
        "; ".join(f"{name}:{'up' if ok else 'down'}" for name, ok, _ in results),
    )
    return 0 if core else 2


def cmd_status(_args: argparse.Namespace) -> int:
    stats = cache.corpus_stats()
    if "error" in stats:
        print(f"corpus: unavailable ({stats['error']})")
    else:
        print(
            f"corpus: {stats['posts']} posts · {stats['subs_warm']} subs warm · "
            f"newest {config.iso(stats['newest_post'])} · {stats['path']}"
        )
    artifact = config.load_json(config.STATUS_PATH, None)
    if not isinstance(artifact, dict):
        print("no status artifact yet - run `reddit probe`")
        return 1
    status = "OK" if artifact.get("ok") else "FAIL"
    print(f"{artifact.get('at_iso')} · {artifact.get('cmd')} · {status} · {artifact.get('reason')}")
    ledger = artifact.get("providers")
    if isinstance(ledger, dict):
        for name, entry in ledger.items():
            if isinstance(entry, dict):
                print(
                    f"  {name:<14} ok={entry.get('ok', 0)} "
                    f"fail={entry.get('fail', 0)} last={entry.get('last', '')}"
                )
    return 0


def cmd_subs(args: argparse.Namespace) -> int:
    if args.reset:
        config.atomic_write(config.SUBS_PATH, json.dumps(list(config.DEFAULT_SUBS), indent=1))
    if args.add:
        config.register_subs(args.add)
    subs = config.default_subs()
    if not args.add and not args.reset:
        print(f"# {len(subs)} subs in the fan-out list - every `reddit search` queries these")
        print("# add one: reddit subs --add PostgreSQL")
        print()
    for sub in subs:
        print(f"r/{sub}")
    return 0


def cmd_mcp(_args: argparse.Namespace) -> int:
    from . import mcp

    return mcp.serve()
