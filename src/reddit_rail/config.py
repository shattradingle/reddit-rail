"""Configuration, state paths, subreddit defaults, and shared helpers."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__version__ = "2.0.0"

HOME = Path.home()
STATE_ROOT = Path(os.environ.get("XDG_STATE_HOME", HOME / ".local" / "state"))
STATE_DIR = Path(os.environ.get("REDDIT_STATE_DIR", STATE_ROOT / "reddit-rail"))
CACHE_DIR = Path(os.environ.get("REDDIT_CACHE_DIR", STATE_DIR / "reddit_cache"))
STATUS_PATH = Path(os.environ.get("REDDIT_STATUS_PATH", STATE_DIR / "reddit_status.json"))
SUBS_PATH = Path(os.environ.get("REDDIT_SUBS_PATH", STATE_DIR / "reddit_subs.json"))
COOLDOWN_PATH = STATE_DIR / "reddit_cooldown.json"

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)
ARCTIC = "https://arctic-shift.photon-reddit.com/api"
RSS = "https://www.reddit.com/r/{sub}/search.rss"
PROBE_POST_ID = "1e5p300"
ATOM = "{http://www.w3.org/2005/Atom}"

# The first pass is kept short because every subreddit costs one rate-limited request.
PRIORITY_SUBS = [
    "programming",
    "ExperiencedDevs",
    "LocalLLaMA",
    "selfhosted",
    "linux",
    "netsec",
    "PostgreSQL",
    "golang",
    "rust",
    "devops",
]

# Full fan-out list used by --all-subs and `reddit warm`.
DEFAULT_SUBS = [
    "programming",
    "ExperiencedDevs",
    "SoftwareArchitecture",
    "Python",
    "golang",
    "rust",
    "cpp",
    "typescript",
    "linux",
    "selfhosted",
    "devops",
    "netsec",
    "PostgreSQL",
    "sqlite",
    "kubernetes",
    "sysadmin",
    "LocalLLaMA",
    "MachineLearning",
    "raspberry_pi",
    "esp32",
    "embedded",
    "electronics",
    "SideProject",
    "SaaS",
]


def now_utc() -> int:
    return int(time.time())


def to_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OverflowError, OSError):
        return "?"


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def url_of(row: dict[str, Any]) -> str:
    permalink = row.get("permalink") or ""
    if str(permalink).startswith("http"):
        return str(permalink)
    return "https://www.reddit.com" + str(permalink)


def tokens(query: str) -> list[str]:
    return [tok for tok in re.split(r"[^a-z0-9]+", query.lower()) if len(tok) > 2]


def atomic_write(path: Path, text: str) -> None:
    """Write beside the target and swap it in, so readers never see a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def normalise_sub(raw: str) -> str:
    """Accept PostgreSQL, r/PostgreSQL, or reddit.com/r/PostgreSQL and return the name."""
    cleaned = raw.strip().rstrip("/")
    match = re.search(r"/r/([A-Za-z0-9_]+)", cleaned)
    if match:
        return match.group(1)
    return cleaned.removeprefix("r/")


def parse_ref(ref: str) -> str | None:
    ref = ref.strip()
    match = re.search(r"/comments/([a-zA-Z0-9]+)", ref)
    if match:
        return match.group(1)
    match = re.search(r"\b([a-z0-9]{5,8})\b", ref)
    return match.group(1) if match else None


def _stored_subs() -> list[str]:
    if SUBS_PATH.exists():
        stored = load_json(SUBS_PATH, None)
        if isinstance(stored, list) and stored:
            return [normalise_sub(str(sub)) for sub in stored]
    return list(DEFAULT_SUBS)


def default_subs(priority: bool = False) -> list[str]:
    stored = _stored_subs()
    if not priority:
        return stored
    tier = [sub for sub in stored if sub in PRIORITY_SUBS]
    extras = [sub for sub in stored if sub not in DEFAULT_SUBS]
    return tier + extras or list(PRIORITY_SUBS)


def register_subs(raw_subs: list[str]) -> list[str]:
    """Split comma-delimited inputs and persist any newly named subreddits."""
    expanded: list[str] = []
    for item in raw_subs:
        expanded.extend(str(item).split(","))
    subs = [normalise_sub(item) for item in expanded if item.strip()]
    known = default_subs()
    added = [sub for sub in subs if sub not in known]
    if added:
        atomic_write(SUBS_PATH, json.dumps(known + added, indent=1))
        log(f"reddit: added to the fan-out list: {', '.join('r/' + sub for sub in added)}")
    return subs


def select_subs(args: Any) -> list[str]:
    subs = getattr(args, "subs", None)
    if subs:
        return register_subs(str(subs).split(","))
    if getattr(args, "all_subs", False):
        return default_subs(priority=False)
    return default_subs(priority=True)
