"""Offline tests for CLI parsing, search output, and the ask command."""

from __future__ import annotations

import json

import pytest

from reddit_rail import cache, cli, config, providers, search

LONG_BODY = "word " * 40


def _post(pid="abc1"):
    return {
        "id": pid,
        "subreddit": "PostgreSQL",
        "title": "index bloat on large tables?",
        "score": 4,
        "num_comments": 6,
        "created_utc": 1777000000,
        "permalink": f"/r/PostgreSQL/comments/{pid}/x/",
        "selftext": "body text",
    }


def _summary(results, failed=None):
    return {
        "query": ["index bloat"],
        "subs": ["PostgreSQL"],
        "results": results,
        "failed": failed or [],
        "candidates": len(results),
        "fetched": 0,
        "requests": 0,
        "seconds": 0.1,
        "corpus_freshness_h": 1.0,
        "providers": {},
    }


@pytest.fixture
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "reddit_cache")
    monkeypatch.setattr(config, "STATUS_PATH", tmp_path / "reddit_status.json")
    monkeypatch.setattr(config, "SUBS_PATH", tmp_path / "reddit_subs.json")
    monkeypatch.setattr(config, "COOLDOWN_PATH", tmp_path / "reddit_cooldown.json")
    monkeypatch.setattr(cache, "_SCHEMA_READY", set())
    return tmp_path


def test_every_subcommand_exists():
    parser = cli.build_parser()
    choices = parser._subparsers._group_actions[0].choices
    for name in ("search", "thread", "sub", "warm", "probe", "status", "subs", "ask", "mcp"):
        assert name in choices


def test_no_command_exits_2():
    assert cli.main([]) == 2


def test_search_needs_a_query():
    with pytest.raises(SystemExit):
        cli.main(["search"])


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as raised:
        cli.main(["--version"])
    assert raised.value.code == 0
    assert "reddit-rail 2.0.0" in capsys.readouterr().out


def test_removed_workers_flag_is_rejected():
    with pytest.raises(SystemExit):
        cli.main(["search", "index bloat", "--workers", "2"])


def test_search_offline_uses_cache_only(tmp_state, monkeypatch, capsys):
    monkeypatch.setattr(cache, "cached_posts_for", lambda sub, query: [_post()])

    def boom(*args, **kwargs):
        raise AssertionError("offline search must never call the network")

    monkeypatch.setattr(providers, "arctic_posts", boom)
    assert cli.main(["search", "index bloat", "--offline", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["query"] == ["index bloat"]
    assert out["results"][0]["id"] == "abc1"


def test_search_json_shape(tmp_state, monkeypatch, capsys):
    monkeypatch.setattr(cache, "cached_posts_for", lambda sub, query: [_post()])
    assert cli.main(["search", "index bloat", "--offline", "--json", "--subs", "PostgreSQL"]) == 0
    out = json.loads(capsys.readouterr().out)
    for key in (
        "query",
        "subs",
        "results",
        "failed",
        "candidates",
        "fetched",
        "requests",
        "seconds",
        "corpus_freshness_h",
        "providers",
    ):
        assert key in out


def test_ask_json_shape(tmp_state, monkeypatch, capsys):
    post = {
        "id": "p1",
        "title": "Is index bloat worth fixing?",
        "subreddit": "PostgreSQL",
        "score": 42,
        "num_comments": 2,
        "created_utc": 1777000000,
        "permalink": "/r/PostgreSQL/comments/p1/x/",
    }
    comments = [
        {"id": "c1", "body": LONG_BODY, "score": 100, "author": "top"},
        {"id": "c2", "body": "short", "score": 1, "author": "meh"},
    ]
    monkeypatch.setattr(search, "collect_search", lambda *args, **kwargs: _summary([post]))
    monkeypatch.setattr(cache, "cached_comments", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        providers, "arctic_comments", lambda pid, max_pages=10, per_page=100: comments
    )
    assert cli.main(["ask", "index bloat", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["coverage"]["threads"] == 1
    assert out["coverage"]["quotes"] == 1
    assert out["threads"][0]["quotes"][0]["author"] == "top"


def test_ask_comment_pool_controls_pages(tmp_state, monkeypatch, capsys):
    comments = [{"id": "c1", "body": LONG_BODY, "score": 20, "author": "top"}]
    seen = {}
    monkeypatch.setattr(search, "collect_search", lambda *args, **kwargs: _summary([_post()]))
    monkeypatch.setattr(cache, "cached_comments", lambda *args, **kwargs: None)

    def fake_comments(pid, max_pages=10, per_page=100):
        seen["max_pages"] = max_pages
        return comments

    monkeypatch.setattr(providers, "arctic_comments", fake_comments)
    assert cli.main(["ask", "index bloat", "--comment-pool", "250", "--json"]) == 0
    assert seen["max_pages"] == 3
    capsys.readouterr()


def test_ask_no_quotes_exits_1(tmp_state, monkeypatch, capsys):
    monkeypatch.setattr(search, "collect_search", lambda *args, **kwargs: _summary([]))
    assert cli.main(["ask", "nothing", "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["threads"] == []
