"""Tests for unsolved pain-point discovery and filtering."""

from __future__ import annotations

import json

from reddit_rail import cli, config, pain, providers


def _now_post(pid: str, title: str, selftext: str = "Need help automating CSV export", **extra):
    base = {
        "id": pid,
        "subreddit": "excel",
        "author": "alice",
        "title": title,
        "selftext": selftext,
        "created_utc": config.now_utc() - 3600,
        "score": 5,
        "num_comments": 0,
        "link_flair_text": "Unsolved",
        "is_robot_indexable": True,
    }
    base.update(extra)
    return base


def test_word_boundary_pain_regex_avoids_substrings():
    assert pain.pain_score(_now_post("p1", "Capital city", "Tissue paper"), 1.0) == 0.0
    assert pain.pain_score(_now_post("p2", "API issue?", "CSV export broken"), 1.0) > 0.0


def test_bot_mod_and_deleted_filters():
    assert pain.is_bot_or_mod("AutoModerator") is True
    assert pain.is_bot_or_mod("RemindMeBot") is True
    assert pain.is_bot_or_mod("excel-ModTeam") is True
    assert pain.is_bot_or_mod("alice") is False

    assert pain.is_deleted_or_removed(_now_post("p1", "t", is_robot_indexable=False)) is True
    assert pain.is_deleted_or_removed(_now_post("p2", "t", author="[deleted]")) is True
    assert pain.is_deleted_or_removed(_now_post("p3", "t", removed_by_category="moderator")) is True
    assert pain.is_deleted_or_removed(_now_post("p4", "t", selftext="[removed]")) is True
    assert pain.is_deleted_or_removed(_now_post("p5", "t")) is False


def test_find_unsolved_pain_filters_and_verifies(monkeypatch):
    posts = [
        _now_post("keep1", "How do I automate invoice CSV?", num_comments=0),
        _now_post("promo1", "I built a SaaS tool for CSV", selftext="Check out my tool"),
        _now_post("solved1", "Excel macro issue", link_flair_text="Solved"),
        _now_post("modrem1", "Help with n8n workflow", num_comments=1),
        _now_post("cmt_solved1", "Stuck on Python script", num_comments=1),
    ]
    monkeypatch.setattr(providers, "arctic_posts", lambda sub, **kw: posts)
    monkeypatch.setattr(providers, "arctic_posts_by_ids", lambda ids: posts)

    def fake_tree(pid: str):
        if pid == "modrem1":
            return [{"id": "c1", "author": "AutoModerator", "body": "Your post has been removed."}]
        if pid == "cmt_solved1":
            return [{"id": "c2", "author": "bob", "body": "Thank you, that worked!"}]
        if pid == "keep1":
            return [{"id": "c3", "author": "AutoModerator", "body": "Welcome to r/excel"}]
        return []

    monkeypatch.setattr(providers, "arctic_comments_tree", fake_tree)
    results = pain.find_unsolved_pain(subs=["excel"], hours=48.0, limit=10, max_comments=2)
    assert [r["id"] for r in results] == ["keep1"]
    assert results[0]["verified_comments"] == 0


def test_cli_pain_json_output(monkeypatch, capsys):
    post = _now_post("keep1", "Help with CSV?", pain_score=4.5, age_hours=1.0, verified_comments=0)
    monkeypatch.setattr(pain, "find_unsolved_pain", lambda **kw: [post])
    rc = cli.main(["pain", "--subs", "excel", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["posts"][0]["id"] == "keep1"
