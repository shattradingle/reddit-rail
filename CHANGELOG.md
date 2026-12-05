# Changelog

All notable changes to reddit-rail. Dates are UTC.

## 2.1.0 - 2026-12-05

- **New `reddit pain` command** (`pain.find_unsolved_pain`): finds recent, unsolved,
  non-promo pain posts using word-boundary pain/promo/solved regexes, bot/mod/deleted/removed
  filtering, `pain_score` ranking, and Arctic Shift `/posts/ids` + `/comments/tree` verification.
- **Arctic Shift rate-limit & timeout fixes** (`providers.py`):
  - Only persist `x-ratelimit-reset` cooldowns on HTTP `429` or `x-ratelimit-remaining == 0`
    (never on normal `200` responses).
  - Add jittered backoff on Arctic Shift `422` timeout responses.
  - Add `arctic_comments_tree`, `arctic_posts_by_ids`, and `is_thread_fresh`.
- **Dead RSS fallback removed**: removed the discontinued Reddit native `.rss` fallback
  (discontinued 2026-11-13) from `providers.py`, `search.py`, and `cmd_probe`.

## Unreleased

- Split the monolithic `rail.py` into `config`, `providers`, `cache`, `search`,
  `formatters`, `commands`, and `cli`. `rail.py` remains a small compatibility facade.
- Initialize the SQLite schema once per database path instead of running it on every
  read and write.
- Wire `--comment-pool` to the number of comment pages fetched by `ask`. Remove the
  unused `--workers` flag and the ignored `--live` flag, so no CLI flag is silently
  ignored.
- Parse provider and cache data defensively and log every handled provider failure.
- Add `ruff` configuration and run `ruff check`, `ruff format --check`, and `pytest -v`
  in CI.
- Tests now cover malformed JSON-RPC payloads, SQLite initialization and deduplication,
  the comment pool, provider retries and fallbacks, and a real import check that proves
  no state is created under `XDG_STATE_HOME`.
- Remove personal subreddit defaults and demo artifacts. The default list is now a
  neutral software, infrastructure, and data set.

## 2.0.0 - 2026-11-21

The version that became a package rather than a single script.

- MCP server. `reddit mcp` exposes `reddit_ask`, `reddit_search` and `reddit_thread`
  over stdio, sharing the CLI cache.
- `reddit ask`. Search, open the top threads, return the highest-scoring comments
  verbatim with score and permalink. Bots and promo replies are filtered out.
- Live by default. `reddit search` tops the corpus up from the archive unless
  `--offline` is passed.
- Comment cache. Threads are stored as JSON as well as rendered markdown, so `ask`
  and `thread` never fetch the same thread twice.
- Hard deadlines. `--deadline` is a real wall: every sleep inside the HTTP layer is
  clamped to it, so a throttled archive cannot hang a command.
- JSON output. `thread` and `sub` gained `--json`; `search` and `ask` already had it.
- Offline tests across the CLI, cache, ranking, quote selection and MCP protocol.
- Packaging: `pip install .`, `pipx install git+...`, `uvx --from git+...`, console
  scripts `reddit` and `reddit-rail`. No runtime dependencies, Python 3.10 or newer.
- CI on Linux, macOS and Windows, Python 3.10 to 3.13.

## 1.0.0 - 2026-11-06

First working version, for one machine.

- `search`, `thread`, `sub`, `warm`, `probe`, `status`, `subs`.
- SQLite corpus, provider health ledger, rate-limit cooldown persisted across processes.
- The four traps documented in the README were each measured, not guessed.
