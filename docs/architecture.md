# How reddit-rail works

This page explains the design so you can judge the code without reading all of it.

## The constraint everything follows from

Reddit has no free, unauthenticated, server-side search. The endpoints people reach for
first do not do what they look like they do. These were measured from a datacenter IP,
and they are the reason this tool is shaped as it is:

| endpoint | what people expect | what it does |
| --- | --- | --- |
| `www.reddit.com/search.rss` | search results | returns r/all trending junk for every query |
| `www.reddit.com/**.json` | search results | 403 without auth from a datacenter IP |
| `www.reddit.com/r/<sub>/search.rss` | search within a sub | works, but 429s after a handful of requests |
| `api.pullpush.io` | the documented fallback | 526/521, down for a while |
| `arctic-shift.photon-reddit.com` | an archive | works: full posts and comment bodies, no auth |

The primary provider is the archive. It has one hard limit: a keyword query must be
scoped to a subreddit or an author. That is why `search` is a fan-out over a sub list
instead of one request.

## Modules

| module | responsibility |
| --- | --- |
| `config.py` | paths, environment variables, defaults, small pure helpers, atomic writes |
| `providers.py` | HTTP pacing, deadlines, provider health, Arctic Shift and RSS clients |
| `cache.py` | SQLite schema, posts, threads, comments, runs, seen subs, status artifact |
| `search.py` | ranking, the shared search pipeline, quote selection, ask orchestration |
| `formatters.py` | markdown for search, ask, threads, and subreddit listings |
| `commands.py` | one function per CLI command |
| `cli.py` | argparse setup and dispatch |
| `mcp.py` | stdio JSON-RPC server and tool handlers |
| `rail.py` | compatibility facade that re-exports the public names |

The flow:

```text
argv -> cli.main -> commands.cmd_* -> search.collect_search -> providers -> cache
                                            |
                                            +-> search.rank -> formatters
                                            |
                                            +-> search.ask_question -> providers -> cache
```

## How the MCP server calls the library

`mcp.py` does not shell out and does not capture CLI stdout. Each tool maps to a library
entry point:

- `reddit_search` calls `search.collect_search` and renders the result with
  `formatters.format_search_md`.
- `reddit_ask` calls `search.ask_question` and renders with `formatters.format_ask_md`.
- `reddit_thread` uses `cache.cached_thread` first, then `providers.arctic_post`,
  `providers.arctic_comments`, and `formatters.render_thread`.

That means CLI and MCP output share the same functions and cannot drift, without a
stdout redirect in the server.

## Three rules the code enforces

1. Nothing is fetched twice while it is fresh. Every post and thread lands in SQLite.
   `cached_*` functions take a freshness window; `search` answers from the corpus first
   and only then tops up. A repeat question costs no network.
2. The archive's window is respected, not fought. Requests are paced (`MIN_INTERVAL`),
   the reset header is persisted to `reddit_cooldown.json` so a second process waits
   instead of burning the window, 422 and 429 responses back off past the lockout, and
   every command carries a request budget and a hard deadline.
3. Missing data is labelled, not invented. RSS rows have no score or date, so they print
   `date n/a` and `?` rather than `1970-01-01` and `0`. A skipped thread is listed in one
   `_skipped:_` line. A degraded multi-word query says so.

## Where the state lives

| path | what |
| --- | --- |
| `$XDG_STATE_HOME/reddit-rail/reddit_cache/cache.db` | posts, threads, comments, runs, seen subs |
| `$XDG_STATE_HOME/reddit-rail/reddit_status.json` | the last run, as recorded by `reddit status` |
| `$XDG_STATE_HOME/reddit-rail/reddit_subs.json` | the per-machine fan-out list |
| `$XDG_STATE_HOME/reddit-rail/reddit_cooldown.json` | provider reset times |

All four are overridable by environment variable. Nothing is written outside state
directories during normal operation. Importing the package does not create state; the
schema and directories are created when a command first touches the cache.

## Limitations

- The primary provider is a third-party public archive. It can be unavailable, rate
  limited, or slow, and the RSS fallback does not provide real keyword search.
- The archive lags the live site. A post created in the last few minutes may be missing.
- The archive can retain removed or deleted content. The tool is read-only and does not
  attempt moderation or authenticity checks.
- Recall is bounded by the subreddit list. There is no global search endpoint to fall
  back on.

## What would make this fail

- The archive goes away. The fallback is Reddit's RSS, which does not really search, so
  the tool degrades to recent posts in a sub and reports the degradation.
- The archive changes its API shape. `providers.arctic_posts` and
  `providers.arctic_comments` are the only two functions that know the schema; the rest
  of the code takes dictionaries.
- The sub list is wrong for the question. Recall is the list. That is a user-editable
  file, not a model.
