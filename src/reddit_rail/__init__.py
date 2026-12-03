"""reddit-rail: Reddit research for your agent. No login, no API key.

Public surface:
    reddit_rail.main       -> the CLI entry point (console script `reddit`)
    reddit_rail.__version__
"""

from __future__ import annotations

from .cli import main
from .config import __version__

__all__ = ["__version__", "main"]
