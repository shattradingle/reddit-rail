"""SQLite corpus cache and run status persistence."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any

from . import config, providers

SCHEMA = """
create table if not exists posts(
  id text primary key, sub text, title text, score integer, num_comments integer,
  created_utc integer, permalink text, selftext text, fetched_at integer);
create table if not exists threads(
  id text primary key, md text, fetched_at integer);
create index if not exists posts_query on posts(sub, created_utc);
create table if not exists comments(post_id text primary key, json text, fetched_at integer);
create table if not exists runs(key text primary key, at integer);
create table if not exists subs_seen(sub text primary key, at integer);
"""

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY: set[str] = set()

POST_COLUMNS = (
    "select id, sub, title, score, num_comments, created_utc, permalink, selftext "
    "from posts where sub=?"
)


def _has_schema(con: sqlite3.Connection) -> bool:
    row = con.execute("select 1 from sqlite_master where type='table' and name='posts'").fetchone()
    return row is not None


def _db() -> sqlite3.Connection:
    """Open the cache and create the schema once per database path per process."""
    db_path = config.CACHE_DIR / "cache.db"
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_path, timeout=20)
    key = str(db_path)
    with _SCHEMA_LOCK:
        if key not in _SCHEMA_READY:
            if not _has_schema(con):
                con.executescript(SCHEMA)
                con.commit()
            _SCHEMA_READY.add(key)
    return con


def _row_to_post(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": row[0],
        "subreddit": row[1],
        "title": row[2],
        "score": row[3],
        "num_comments": row[4],
        "created_utc": row[5],
        "permalink": row[6],
        "selftext": row[7],
        "_via": "cache",
    }


def _post_values(row: dict[str, Any], fetched_at: int) -> tuple[Any, ...]:
    return (
        row.get("id"),
        row.get("subreddit") or row.get("sub"),
        row.get("title"),
        config.to_int(row.get("score")),
        config.to_int(row.get("num_comments")),
        config.to_int(row.get("created_utc")),
        row.get("permalink") or "",
        (row.get("selftext") or "")[:20000],
        fetched_at,
    )


def cache_posts(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    fetched_at = config.now_utc()
    payload = [_post_values(row, fetched_at) for row in rows]
    with contextlib.closing(_db()) as con, con:
        con.executemany("insert or replace into posts values(?,?,?,?,?,?,?,?,?)", payload)


def mark_run(sub: str, query: str) -> None:
    with contextlib.closing(_db()) as con, con:
        con.execute(
            "insert or replace into runs values(?,?)",
            (f"{sub}|{query.lower()}", config.now_utc()),
        )


def cached_query(sub: str, query: str, fresh_h: float) -> list[dict[str, Any]] | None:
    """Return cached posts for (sub, query) if that pair was fetched recently, else None."""
    try:
        with contextlib.closing(_db()) as con:
            row = con.execute(
                "select at from runs where key=?",
                (f"{sub}|{query.lower()}",),
            ).fetchone()
            if not row or config.now_utc() - row[0] > fresh_h * 3600:
                return None
            rows = con.execute(POST_COLUMNS, (sub,)).fetchall()
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: cached_query failed for r/{sub}: {err}")
        return None
    toks = config.tokens(query)
    return [
        _row_to_post(row)
        for row in rows
        if any(tok in f"{row[2]} {row[7]}".lower() for tok in toks)
    ]


def mark_seen(sub: str) -> None:
    with contextlib.closing(_db()) as con, con:
        con.execute("insert or replace into subs_seen values(?,?)", (sub, config.now_utc()))


def seen_age_h(sub: str) -> float | None:
    try:
        with contextlib.closing(_db()) as con:
            row = con.execute("select at from subs_seen where sub=?", (sub,)).fetchone()
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: seen_age_h failed for r/{sub}: {err}")
        return None
    return None if not row else (config.now_utc() - row[0]) / 3600.0


def cached_posts_for(sub: str, query: str, window: str | None = None) -> list[dict[str, Any]]:
    """Keyword filter over the cached posts for one sub without network I/O."""
    del window
    try:
        with contextlib.closing(_db()) as con:
            rows = con.execute(POST_COLUMNS, (sub,)).fetchall()
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: cached_posts_for failed for r/{sub}: {err}")
        return []
    toks = config.tokens(query)
    out = []
    for row in rows:
        blob = f"{row[2]} {row[7]}".lower()
        if toks and not any(tok in blob for tok in toks):
            continue
        out.append(_row_to_post(row))
    return out


def prune(post_days: int = 180, thread_days: int = 21, max_posts: int = 200_000) -> int:
    """Keep the SQLite cache bounded by age and row count."""
    removed = 0
    now = config.now_utc()
    with contextlib.closing(_db()) as con:
        with con:
            removed += con.execute(
                "delete from posts where created_utc < ?",
                (now - post_days * 86400,),
            ).rowcount
            removed += con.execute(
                "delete from threads where fetched_at < ?",
                (now - thread_days * 86400,),
            ).rowcount
            count = con.execute("select count(*) from posts").fetchone()[0]
            if count > max_posts:
                removed += con.execute(
                    "delete from posts where id in "
                    "(select id from posts order by fetched_at limit ?)",
                    (count - max_posts,),
                ).rowcount
        if removed:
            con.execute("vacuum")
    return removed


def cache_thread(pid: str, md: str) -> None:
    with contextlib.closing(_db()) as con, con:
        con.execute("insert or replace into threads values(?,?,?)", (pid, md, config.now_utc()))


def cached_thread(pid: str, max_age_h: float = 72) -> str | None:
    try:
        with contextlib.closing(_db()) as con:
            row = con.execute("select md, fetched_at from threads where id=?", (pid,)).fetchone()
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: cached_thread failed for {pid}: {err}")
        return None
    if row and config.now_utc() - row[1] < max_age_h * 3600:
        return row[0]
    return None


def cache_comments(pid: str, comments: list[dict[str, Any]]) -> None:
    """Store raw comments as JSON so ask and thread share fetches."""
    with contextlib.closing(_db()) as con, con:
        con.execute(
            "insert or replace into comments values(?,?,?)",
            (pid, json.dumps(comments), config.now_utc()),
        )


def cached_comments(pid: str, max_age_h: float = 72) -> list[dict[str, Any]] | None:
    try:
        with contextlib.closing(_db()) as con:
            row = con.execute(
                "select json, fetched_at from comments where post_id=?",
                (pid,),
            ).fetchone()
    except (sqlite3.Error, OSError) as err:
        config.log(f"reddit: cached_comments failed for {pid}: {err}")
        return None
    if not row or config.now_utc() - row[1] >= max_age_h * 3600:
        return None
    try:
        parsed = json.loads(row[0])
    except json.JSONDecodeError as err:
        config.log(f"reddit: corrupt comment cache for {pid}: {err}")
        return None
    if not isinstance(parsed, list):
        return None
    return [item for item in parsed if isinstance(item, dict)]


def corpus_stats() -> dict[str, Any]:
    try:
        with contextlib.closing(_db()) as con:
            count, newest = con.execute("select count(*), max(created_utc) from posts").fetchone()
            subs = con.execute("select count(*) from subs_seen").fetchone()[0]
    except (sqlite3.Error, OSError) as err:
        return {"error": str(err)}
    return {
        "posts": count or 0,
        "subs_warm": subs,
        "newest_post": newest or 0,
        "path": str(config.CACHE_DIR / "cache.db"),
    }


def write_status(
    cmd: str,
    ok: bool,
    detail: str,
    providers_summary: dict[str, Any] | None = None,
) -> None:
    payload = {
        "at": config.now_utc(),
        "at_iso": datetime.now(tz=timezone.utc).isoformat(timespec="seconds"),
        "cmd": cmd,
        "ok": bool(ok),
        "code": 0 if ok else 1,
        "reason": detail,
        "providers": providers_summary
        if providers_summary is not None
        else providers.HEALTH.summary(),
    }
    try:
        config.atomic_write(config.STATUS_PATH, json.dumps(payload, indent=1))
    except OSError as err:
        config.log(f"reddit: could not write status: {err}")
