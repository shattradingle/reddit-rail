"""HTTP pacing, deadline enforcement, provider health, and archive clients."""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from . import config


class Health:
    """Per-provider outcome ledger for the current run."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.data: dict[str, dict[str, Any]] = {}

    def record(self, provider: str, ok: bool, detail: str, code: int = 0) -> None:
        with self.lock:
            entry = self.data.setdefault(provider, {"ok": 0, "fail": 0, "last": ""})
            entry["ok" if ok else "fail"] += 1
            entry["last"] = f"{code} {detail}".strip()
            entry["code"] = code
            entry["at"] = config.now_utc()

    def summary(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            return {key: dict(value) for key, value in self.data.items()}


HEALTH = Health()
DEADLINE = [0.0]
_PACE_LOCK = threading.Lock()
_LAST_CALL = [0.0]
MIN_INTERVAL = float(os.environ.get("REDDIT_MIN_INTERVAL", "0.45"))


class FetchError(Exception):
    def __init__(self, code: int, body: str) -> None:
        self.code = code
        self.body = body
        super().__init__(f"HTTP {code}: {body[:160]}")


def set_deadline(seconds: float | None) -> None:
    """Set a monotonic deadline for this command; every fetch sleep clamps to it."""
    DEADLINE[0] = (time.monotonic() + float(seconds)) if seconds else 0.0


def _left() -> float | None:
    return None if not DEADLINE[0] else DEADLINE[0] - time.monotonic()


def _sleep(seconds: float) -> None:
    left = _left()
    if left is not None:
        if left <= 0:
            raise FetchError(0, "deadline reached")
        seconds = min(seconds, left)
    if seconds > 0:
        time.sleep(seconds)


def _pace() -> None:
    with _PACE_LOCK:
        wait = MIN_INTERVAL - (time.time() - _LAST_CALL[0])
        if wait > 0:
            _sleep(wait)
        _LAST_CALL[0] = time.time()


def _note_reset(provider: str, headers: Any, default: int = 0) -> int:
    """Persist x-ratelimit-reset so separate processes respect the rolling window."""
    secs = default
    raw_reset = headers.get("x-ratelimit-reset") if headers else None
    if raw_reset:
        try:
            secs = int(float(raw_reset))
        except (TypeError, ValueError):
            secs = default
    if secs > 0:
        cooldown = config.load_json(config.COOLDOWN_PATH, {})
        until = config.now_utc() + secs
        if until > int(cooldown.get(provider, 0)):
            cooldown[provider] = until
            try:
                config.atomic_write(config.COOLDOWN_PATH, json.dumps(cooldown))
            except OSError as err:
                config.log(f"reddit: could not persist cooldown: {err}")
    return secs


def _wait_global_cooldown(provider: str) -> None:
    cooldown = config.load_json(config.COOLDOWN_PATH, {})
    until = int(cooldown.get(provider, 0))
    left = until - config.now_utc()
    if left > 0:
        _sleep(min(left, 45))


def _read_error_body(err: urllib.error.HTTPError) -> str:
    try:
        return err.read().decode("utf-8", "replace")
    except OSError as read_err:
        config.log(f"reddit: could not read HTTP error body: {read_err}")
        return ""


def _backoff_http_error(err: urllib.error.HTTPError, provider: str, attempt: int) -> FetchError:
    body = _read_error_body(err)
    fetch_err = FetchError(err.code, body)
    HEALTH.record(provider, False, body[:120] or str(err.reason), err.code)
    if err.code in (400, 403, 404):
        raise fetch_err
    if err.code == 429:
        reset = _note_reset(provider, err.headers, default=20)
        _sleep(min(reset + 0.5, 45))
    elif provider == "arctic-shift" and err.code == 422:
        _sleep(min(20 * (attempt + 1), 75))
    elif err.code in (500, 502, 503, 504, 520, 521, 522, 526, 422):
        _sleep(1.5 * (attempt + 1))
    else:
        _sleep(1.0)
    return fetch_err


def _open(req: urllib.request.Request, provider: str, timeout: int) -> str:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
        _note_reset(provider, resp.headers)
        HEALTH.record(provider, True, "ok", resp.status)
        return body


def get(
    url: str,
    provider: str,
    tries: int = 3,
    timeout: int = 25,
    headers: dict[str, str] | None = None,
) -> str:
    """Paced GET with backoff and persistent rate-limit tracking."""
    hdrs = {"User-Agent": config.UA, "Accept": "*/*"}
    if headers:
        hdrs.update(headers)
    last = FetchError(0, "no attempt")
    for attempt in range(tries):
        _pace()
        _wait_global_cooldown(provider)
        req = urllib.request.Request(url, headers=hdrs)
        try:
            return _open(req, provider, timeout)
        except urllib.error.HTTPError as err:
            last = _backoff_http_error(err, provider, attempt)
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            last = FetchError(0, str(err))
            HEALTH.record(provider, False, str(err)[:120], 0)
            _sleep(1.5 * (attempt + 1))
    raise last


def _decode_json_response(body: str, provider: str) -> dict[str, Any]:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as err:
        raise FetchError(0, f"invalid JSON from {provider}: {err}") from err
    if not isinstance(parsed, dict):
        raise FetchError(0, f"unexpected JSON payload from {provider}")
    return parsed


def _data_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Boundary check for the archive's `data` array."""
    rows = data.get("data")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _query_arctic(sub: str, query: str, limit: int, sort: str, tries: int) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"subreddit": sub, "limit": min(limit, 100), "sort": sort}
    if query:
        params["query"] = query
    url = f"{config.ARCTIC}/posts/search?{urllib.parse.urlencode(params)}"
    err = "no attempt"
    for attempt in range(tries):
        try:
            data = _decode_json_response(get(url, "arctic-shift"), "arctic-shift")
        except FetchError as fetch_err:
            raise FetchError(fetch_err.code, fetch_err.body) from fetch_err
        err = str(data.get("error") or "")
        if not err:
            return _data_rows(data)
        if "imeout" not in err:
            raise FetchError(422, err)
        _sleep(1.0 * (attempt + 1))
    raise FetchError(422, err)


def arctic_posts(
    sub: str,
    query: str = "",
    limit: int = 100,
    sort: str = "desc",
    tries: int = 3,
) -> list[dict[str, Any]]:
    """Search one subreddit, retrying a timed-out query as its longest token."""
    variants = [query] if not query else [query, max(query.split(), key=len)]
    err = "no attempt"
    for candidate in variants:
        try:
            rows = _query_arctic(sub, candidate, limit, sort, tries)
        except FetchError as fetch_err:
            err = fetch_err.body
            if fetch_err.code == 422 and "imeout" in fetch_err.body:
                continue
            raise
        if candidate != query:
            config.log(f"reddit: '{query}' timed out; searched '{candidate}' instead")
        return rows
    raise FetchError(422, err)


def arctic_post(post_id: str) -> dict[str, Any] | None:
    url = f"{config.ARCTIC}/posts/ids?ids={urllib.parse.quote(post_id)}"
    data = _decode_json_response(get(url, "arctic-shift"), "arctic-shift")
    rows = _data_rows(data)
    return rows[0] if rows else None


def arctic_comments(
    link_id: str,
    max_pages: int = 10,
    per_page: int = 100,
) -> list[dict[str, Any]]:
    """Fetch comments for a post by paging backwards on created_utc."""
    out: list[dict[str, Any]] = []
    seen: set[Any] = set()
    before: int | None = None
    page_size = min(max(1, int(per_page)), 100)
    for _ in range(max(1, int(max_pages))):
        quoted_link = urllib.parse.quote(link_id)
        url = f"{config.ARCTIC}/comments/search?link_id={quoted_link}&limit={page_size}"
        if before:
            url += f"&before={before}"
        try:
            data = _decode_json_response(get(url, "arctic-shift"), "arctic-shift")
        except FetchError as err:
            config.log(f"reddit: comment page failed for {link_id}: {err.body[:120]}")
            break
        if data.get("error"):
            config.log(f"reddit: comment page error for {link_id}: {data.get('error')}")
            break
        rows = _data_rows(data)
        fresh = [comment for comment in rows if comment.get("id") not in seen]
        for comment in fresh:
            seen.add(comment.get("id"))
        out.extend(fresh)
        if len(rows) < page_size or not fresh:
            break
        before = min(int(comment.get("created_utc", 0)) for comment in rows)
        if before <= 0:
            break
    return out


def _parse_rss_entries(root: ET.Element, sub: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in root.findall(f"{config.ATOM}entry"):
        link = entry.find(f"{config.ATOM}link")
        href = link.get("href") if link is not None else ""
        match = re.search(r"/comments/([a-z0-9]+)/", href)
        if not match:
            continue
        out.append(
            {
                "id": match.group(1),
                "subreddit": sub,
                "title": (entry.findtext(f"{config.ATOM}title") or "").strip(),
                "permalink": href,
                "created_utc": 0,
                "score": 0,
                "num_comments": 0,
                "selftext": "",
                "_via": "rss",
            }
        )
    return out


def rss_search(
    sub: str,
    query: str,
    window: str = "all",
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Fallback subreddit search via Reddit Atom RSS."""
    cooldown = config.load_json(config.COOLDOWN_PATH, {})
    if cooldown.get("rss", 0) > config.now_utc():
        left = cooldown["rss"] - config.now_utc()
        raise FetchError(429, f"rss cooling down for {left}s")
    url = (
        config.RSS.format(sub=urllib.parse.quote(sub))
        + "?q="
        + urllib.parse.quote(query)
        + f"&restrict_sr=1&sort=relevance&t={window}&limit={min(limit, 100)}"
    )
    try:
        body = get(url, "reddit-rss", tries=2, headers={"Accept": "application/rss+xml"})
    except FetchError as err:
        if err.code == 429:
            cooldown["rss"] = config.now_utc() + 900
            config.atomic_write(config.COOLDOWN_PATH, json.dumps(cooldown))
        raise
    try:
        root = ET.fromstring(body)
    except ET.ParseError as err:
        raise FetchError(0, f"malformed RSS XML: {err}") from err
    return _parse_rss_entries(root, sub)


def probe_one(name: str, fn: Any) -> tuple[str, bool, str]:
    started = time.time()
    try:
        fn()
        return name, True, f"{(time.time() - started) * 1000:.0f}ms"
    except FetchError as err:
        return name, False, f"{err.code or 'ERR'} {err.body[:90]}"
    except (OSError, json.JSONDecodeError, ET.ParseError, ValueError) as err:
        return name, False, str(err)[:90]
