"""Offline tests for the CLI, config, cache, ranking, formatting, and ask flow."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from reddit_rail import cache, config, formatters, providers, search


def _post(
    pid="abc1", sub="PostgreSQL", title="index bloat on large tables?", created_utc=1777000000
):
    return {
        "id": pid,
        "subreddit": sub,
        "title": title,
        "score": 4,
        "num_comments": 6,
        "created_utc": created_utc,
        "permalink": f"/r/{sub}/comments/{pid}/x/",
        "selftext": "body text",
    }


@pytest.fixture
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "reddit_cache")
    monkeypatch.setattr(config, "STATUS_PATH", tmp_path / "reddit_status.json")
    monkeypatch.setattr(config, "SUBS_PATH", tmp_path / "reddit_subs.json")
    monkeypatch.setattr(config, "COOLDOWN_PATH", tmp_path / "reddit_cooldown.json")
    monkeypatch.setattr(cache, "_SCHEMA_READY", set())
    return tmp_path


def test_tokens_drops_short_words_and_punctuation():
    assert config.tokens("INDEX: bloat?") == ["index", "bloat"]


def test_tokens_empty_query():
    assert config.tokens("") == []


def test_to_int_handles_malformed_values():
    assert config.to_int("12") == 12
    assert config.to_int("not a number") == 0
    assert config.to_int(None, default=7) == 7


def test_url_of_relative_and_absolute_permalinks():
    assert config.url_of({"permalink": "/r/PostgreSQL/comments/abc/x/"}) == (
        "https://www.reddit.com/r/PostgreSQL/comments/abc/x/"
    )
    absolute = "https://www.reddit.com/r/x/comments/abc/x/"
    assert config.url_of({"permalink": absolute}) == absolute


def test_state_paths_live_under_the_state_dir():
    assert "reddit-rail" in str(config.STATE_DIR)
    assert str(config.STATE_DIR) in str(config.CACHE_DIR)
    assert str(config.STATE_DIR) in str(config.STATUS_PATH)


def test_import_does_not_create_state(tmp_path):
    state_home = tmp_path / "state"
    env = os.environ.copy()
    for key in [key for key in env if key.startswith("REDDIT_")]:
        env.pop(key)
    env["XDG_STATE_HOME"] = str(state_home)
    env["HOME"] = str(tmp_path / "home")
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    proc = subprocess.run(
        [sys.executable, "-c", "import reddit_rail"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    assert not state_home.exists()


def test_cache_roundtrip_returns_the_post(tmp_state):
    cache.cache_posts([_post()])
    cache.mark_run("PostgreSQL", "index bloat")
    rows = cache.cached_query("PostgreSQL", "index bloat", fresh_h=6)
    assert rows is not None and len(rows) == 1
    assert rows[0]["id"] == "abc1"
    assert rows[0]["_via"] == "cache"


def test_stale_cache_is_not_used(tmp_state):
    cache.cache_posts([_post()])
    cache.mark_run("PostgreSQL", "index bloat")
    assert cache.cached_query("PostgreSQL", "index bloat", fresh_h=-1) is None


def test_missing_run_is_not_used(tmp_state):
    cache.cache_posts([_post()])
    assert cache.cached_query("PostgreSQL", "never fetched", fresh_h=6) is None


def test_query_must_match_the_post(tmp_state):
    cache.cache_posts([_post()])
    cache.mark_run("PostgreSQL", "zzz")
    assert cache.cached_query("PostgreSQL", "zzz", fresh_h=6) == []


def test_cache_dedupes_by_post_id(tmp_state):
    cache.cache_posts([_post(title="first title")])
    cache.cache_posts([_post(title="second title")])
    con = sqlite3.connect(config.CACHE_DIR / "cache.db")
    count, title = con.execute("select count(*), max(title) from posts").fetchone()
    con.close()
    assert count == 1
    assert title == "second title"


def test_cache_runs_schema_discovery_once_per_path(tmp_state, monkeypatch):
    calls = {"count": 0}
    original = cache._has_schema

    def counted(con):
        calls["count"] += 1
        return original(con)

    monkeypatch.setattr(cache, "_has_schema", counted)
    cache.cache_posts([_post(pid="a1")])
    cache.cache_posts([_post(pid="a2")])
    assert calls["count"] == 1


def test_thread_cache_roundtrip_and_expiry(tmp_state):
    cache.cache_thread("abc1", "# thread\nbody")
    assert cache.cached_thread("abc1") == "# thread\nbody"
    assert cache.cached_thread("abc1", max_age_h=-1) is None
    assert cache.cached_thread("missing") is None


def test_corrupt_comment_cache_is_rejected(tmp_state):
    cache.cache_posts([_post()])
    con = sqlite3.connect(config.CACHE_DIR / "cache.db")
    con.execute("insert or replace into comments values(?,?,?)", ("abc1", "{not json", 0))
    con.commit()
    con.close()
    assert cache.cached_comments("abc1") is None


def test_seen_age_and_prune(tmp_state):
    cache.cache_posts([_post(created_utc=100)])
    cache.mark_seen("PostgreSQL")
    assert cache.seen_age_h("PostgreSQL") is not None
    assert cache.seen_age_h("never") is None
    assert cache.prune(post_days=1) >= 1


def test_parse_ref_forms():
    assert config.parse_ref("https://www.reddit.com/r/x/comments/1e5p300/title/") == "1e5p300"
    assert config.parse_ref("1e5p300") == "1e5p300"
    assert config.parse_ref("!!!") is None


def test_normalise_sub_forms():
    assert config.normalise_sub("PostgreSQL") == "PostgreSQL"
    assert config.normalise_sub("r/PostgreSQL") == "PostgreSQL"
    assert config.normalise_sub("https://reddit.com/r/PostgreSQL/") == "PostgreSQL"


def test_register_subs_splits_and_persists(tmp_state):
    subs = config.register_subs(["PostgreSQL,jsonb", "r/migrations"])
    assert subs == ["PostgreSQL", "jsonb", "migrations"]
    saved = json.loads((tmp_state / "reddit_subs.json").read_text())
    assert "jsonb" in saved and "migrations" in saved


def test_priority_subs_include_session_additions(tmp_state):
    config.register_subs(["jsonb"])
    priority = config.default_subs(priority=True)
    assert "jsonb" in priority
    assert all(sub in priority for sub in config.PRIORITY_SUBS)


def test_rank_prefers_title_hits_and_filters_window():
    old = _post(pid="old", title="nothing here", created_utc=1)
    old["num_comments"] = 0
    new = _post(pid="new", title="index bloat guide", created_utc=int(time.time()))
    new["num_comments"] = 0
    got = search.rank([old, new], "index bloat", window="month", limit=10)
    assert [row["id"] for row in got] == ["new"]


def test_rank_respects_limit():
    rows = [_post(pid=f"p{i}", title=f"index bloat {i}") for i in range(10)]
    assert len(search.rank(rows, "index bloat", limit=3)) == 3


def test_rank_drops_posts_without_a_term():
    assert search.rank([_post(title="cats")], "index bloat") == []


def test_render_thread_skips_deleted_and_indents_replies(tmp_state):
    post = {
        "title": "T",
        "subreddit": "PostgreSQL",
        "author": "a",
        "created_utc": 1,
        "score": 2,
        "num_comments": 3,
        "selftext": "body",
        "permalink": "/r/PostgreSQL/comments/p/t/",
    }
    comments = [
        {
            "id": "c1",
            "parent_id": "t3_p",
            "body": "top level",
            "score": 10,
            "author": "u1",
            "created_utc": 1,
        },
        {
            "id": "c2",
            "parent_id": "t1_c1",
            "body": "a reply",
            "score": 5,
            "author": "u2",
            "created_utc": 1,
        },
        {
            "id": "c3",
            "parent_id": "t1_c1",
            "body": "[deleted]",
            "score": 1,
            "author": "u3",
            "created_utc": 1,
        },
    ]
    markdown = formatters.render_thread(post, comments, top=10)
    assert "# T" in markdown and "top level" in markdown and "a reply" in markdown
    assert "> a reply" in markdown


def test_clean_comment_strips_markdown_and_urls():
    raw = "**bold** https://x.test/y see [this](https://x.test) ![img](i.png)"
    assert search.clean_comment(raw) == "bold see this"


def test_pick_quotes_filters_length_and_dedupes():
    long_text = "word " * 40
    comments = [
        {"body": "short", "score": 9, "author": "a", "created_utc": 1},
        {"body": long_text, "score": 8, "author": "b", "created_utc": 1},
        {"body": long_text, "score": 7, "author": "c", "created_utc": 1},
        {"body": "[removed]", "score": 99, "author": "d", "created_utc": 1},
    ]
    quotes = search.pick_quotes(comments, 5)
    assert len(quotes) == 1
    assert quotes[0]["author"] == "b"


def test_comment_pages_from_pool():
    assert search.comment_pages(1) == 1
    assert search.comment_pages(120) == 2
    assert search.comment_pages(250) == 3
    assert search.comment_pages(0) == 1


def test_write_status_persists_last_run(tmp_state):
    cache.write_status("search", True, "1 hit", providers_summary={"arctic-shift": {"ok": 1}})
    data = json.loads((tmp_state / "reddit_status.json").read_text())
    assert data["cmd"] == "search" and data["ok"] is True
    assert data["providers"]["arctic-shift"]["ok"] == 1


def test_health_ledger_counts_ok_and_fail():
    health = providers.Health()
    health.record("p", True, "ok", 200)
    health.record("p", False, "boom", 429)
    assert health.summary()["p"]["ok"] == 1
    assert health.summary()["p"]["fail"] == 1
