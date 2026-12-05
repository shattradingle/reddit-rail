"""Offline tests for provider parsing, retries, fallbacks, and partial failures."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from reddit_rail import cache, config, providers, search


@pytest.fixture
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "reddit_cache")
    monkeypatch.setattr(config, "STATUS_PATH", tmp_path / "reddit_status.json")
    monkeypatch.setattr(config, "SUBS_PATH", tmp_path / "reddit_subs.json")
    monkeypatch.setattr(config, "COOLDOWN_PATH", tmp_path / "reddit_cooldown.json")
    monkeypatch.setattr(cache, "_SCHEMA_READY", set())
    return tmp_path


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


def test_arctic_posts_falls_back_to_longest_token(monkeypatch):
    timeout = json.dumps({"error": "Timeout. Maybe slow down a bit"})
    hit = json.dumps({"data": [{"id": "p1"}]})
    responses = iter([timeout, timeout, timeout, hit])
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: next(responses))
    monkeypatch.setattr(providers, "_sleep", lambda seconds: None)
    rows = providers.arctic_posts("PostgreSQL", "index bloat")
    assert rows == [{"id": "p1"}]


def test_arctic_posts_propagates_non_timeout_error(monkeypatch):
    body = json.dumps({"error": "bad query"})
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: body)
    with pytest.raises(providers.FetchError) as raised:
        providers.arctic_posts("PostgreSQL", "index")
    assert raised.value.code == 422
    assert "bad query" in raised.value.body


def test_arctic_posts_propagates_http_error(monkeypatch):
    def boom(*args, **kwargs):
        raise providers.FetchError(500, "down")

    monkeypatch.setattr(providers, "get", boom)
    with pytest.raises(providers.FetchError) as raised:
        providers.arctic_posts("PostgreSQL", "index")
    assert raised.value.code == 500


def test_arctic_posts_rejects_malformed_json(monkeypatch):
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: "not json")
    with pytest.raises(providers.FetchError) as raised:
        providers.arctic_posts("PostgreSQL", "index")
    assert "invalid JSON" in raised.value.body


def test_arctic_posts_treats_non_list_data_as_empty(monkeypatch):
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: json.dumps({"data": "no"}))
    assert providers.arctic_posts("PostgreSQL", "index") == []


def test_arctic_comments_returns_partial_on_page_error(monkeypatch):
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: json.dumps({"error": "down"}))
    assert providers.arctic_comments("p1", max_pages=2) == []


def test_arctic_comments_pages_and_dedupes(monkeypatch):
    pages = iter(
        [
            json.dumps({"data": [{"id": "c1", "created_utc": 10}, {"id": "c2", "created_utc": 9}]}),
            json.dumps({"data": [{"id": "c2", "created_utc": 9}, {"id": "c3", "created_utc": 8}]}),
        ]
    )
    monkeypatch.setattr(providers, "get", lambda *args, **kwargs: next(pages))
    comments = providers.arctic_comments("p1", max_pages=2, per_page=2)
    assert [comment["id"] for comment in comments] == ["c1", "c2", "c3"]


def test_note_reset_ignores_normal_200_with_remaining_quota(tmp_state):
    secs = providers._note_reset(
        "arctic-shift", {"x-ratelimit-remaining": "15", "x-ratelimit-reset": "30"}
    )
    assert secs == 0
    assert not config.COOLDOWN_PATH.exists()


def test_note_reset_persists_when_remaining_zero_and_merges(tmp_state):
    config.atomic_write(config.COOLDOWN_PATH, json.dumps({"other": 9999999999}))
    secs = providers._note_reset(
        "arctic-shift", {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "25"}
    )
    assert secs == 25
    saved = config.load_json(config.COOLDOWN_PATH, {})
    assert saved["other"] == 9999999999
    assert saved["arctic-shift"] > config.now_utc()


def test_note_reset_persists_on_force_429(tmp_state):
    secs = providers._note_reset("arctic-shift", {"x-ratelimit-reset": "15"}, force=True)
    assert secs == 15
    saved = config.load_json(config.COOLDOWN_PATH, {})
    assert "arctic-shift" in saved


def test_arctic_posts_by_ids_and_comments_tree(monkeypatch):
    def fake_get(url, provider, **kwargs):
        if "/posts/ids" in url:
            return json.dumps({"data": [{"id": "p1"}, {"id": "p2"}]})
        if "/comments/tree" in url:
            return json.dumps({"data": [{"id": "c1", "body": "hello"}]})
        return json.dumps({"data": []})

    monkeypatch.setattr(providers, "get", fake_get)
    posts = providers.arctic_posts_by_ids(["p1", "p2"])
    assert [p["id"] for p in posts] == ["p1", "p2"]
    tree = providers.arctic_comments_tree("p1")
    assert tree[0]["id"] == "c1"


def test_is_thread_fresh(monkeypatch):
    now = config.now_utc()
    monkeypatch.setattr(
        providers,
        "arctic_post",
        lambda pid: {"id": pid, "author": "alice", "created_utc": now - 3600},
    )
    assert providers.is_thread_fresh("p1", max_age_hours=24.0) is True
    assert providers.is_thread_fresh("p1", max_age_hours=0.5) is False
    monkeypatch.setattr(
        providers,
        "arctic_post",
        lambda pid: {"id": pid, "author": "[deleted]", "created_utc": now - 100},
    )
    assert providers.is_thread_fresh("p1") is False


def test_http_get_wraps_timeout_and_retries(monkeypatch):
    calls = {"count": 0}

    def fake_urlopen(*args, **kwargs):
        calls["count"] += 1
        raise TimeoutError("slow")

    monkeypatch.setattr(providers.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(providers, "_pace", lambda: None)
    monkeypatch.setattr(providers, "_wait_global_cooldown", lambda provider: None)
    monkeypatch.setattr(providers, "_sleep", lambda seconds: None)
    with pytest.raises(providers.FetchError) as raised:
        providers.get("https://example.test", "test", tries=2)
    assert calls["count"] == 2
    assert raised.value.code == 0


def test_http_get_does_not_retry_on_404(monkeypatch):
    calls = {"count": 0}

    def fake_urlopen(*args, **kwargs):
        calls["count"] += 1
        raise urllib.error.HTTPError(
            "https://example.test", 404, "not found", {}, io.BytesIO(b"nope")
        )

    monkeypatch.setattr(providers.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(providers, "_pace", lambda: None)
    monkeypatch.setattr(providers, "_wait_global_cooldown", lambda provider: None)
    with pytest.raises(providers.FetchError) as raised:
        providers.get("https://example.test", "test", tries=3)
    assert calls["count"] == 1
    assert raised.value.code == 404


def test_collect_search_reports_arctic_failing(tmp_state, monkeypatch):
    monkeypatch.setattr(cache, "cached_posts_for", lambda sub, query: [])
    monkeypatch.setattr(cache, "seen_age_h", lambda sub: None)

    def arctic_fails(*args, **kwargs):
        raise providers.FetchError(422, "Timeout. Maybe slow down a bit")

    monkeypatch.setattr(providers, "arctic_posts", arctic_fails)
    summary = search.collect_search(["PostgreSQL"], ["index bloat"], live=True)
    assert summary["failed"] == ["PostgreSQL"]
    assert summary["requests"] == 1
    assert summary["results"] == []


def test_collect_search_reports_both_providers_failing(tmp_state, monkeypatch):
    monkeypatch.setattr(cache, "cached_posts_for", lambda sub, query: [])
    monkeypatch.setattr(cache, "seen_age_h", lambda sub: None)

    def arctic_fails(*args, **kwargs):
        raise providers.FetchError(429, "locked")

    monkeypatch.setattr(providers, "arctic_posts", arctic_fails)
    summary = search.collect_search(["PostgreSQL"], ["index bloat"], live=True)
    assert summary["failed"] == ["PostgreSQL"]
    assert summary["requests"] == 1
    assert summary["results"] == []


def test_collect_search_stops_when_the_window_is_closed(tmp_state, monkeypatch):
    monkeypatch.setattr(cache, "cached_posts_for", lambda sub, query: [])
    monkeypatch.setattr(cache, "seen_age_h", lambda sub: None)

    def arctic_fails(*args, **kwargs):
        raise providers.FetchError(429, "locked")

    monkeypatch.setattr(providers, "arctic_posts", arctic_fails)
    summary = search.collect_search(["PostgreSQL", "linux"], ["index bloat"], live=True)
    assert summary["requests"] == 1
    assert summary["failed"] == ["PostgreSQL"]
