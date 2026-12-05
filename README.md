# reddit-rail

Search Reddit and read whole threads from the command line. No login, no API key, no
account, and no per-request bill. It is built for one job: putting real Reddit answers
in front of you or your agent, with the link back to the source.

```console
$ reddit search "index bloat" --subs PostgreSQL --limit 20
$ reddit ask "is index bloat worth fixing" --subs PostgreSQL
$ reddit thread 1e5p300
```

| You have | You want | Go to |
| --- | --- | --- |
| an agent with MCP support | Reddit as a tool | [MCP server](#mcp-server) |
| a terminal | answers with the source attached | [Quick start](#quick-start) |
| neither | to see the output shape | [Example](#example) |

## Quick start

```console
$ uvx --from git+https://github.com/shattradingle/reddit-rail reddit --version
reddit-rail 2.1.0

$ uvx --from git+https://github.com/shattradingle/reddit-rail reddit search "index bloat" --subs PostgreSQL --limit 3
```

Without `uvx`, the package is stdlib-only and installs in place:

```console
$ git clone https://github.com/shattradingle/reddit-rail && cd reddit-rail
$ pip install .
$ reddit --help
```

## Example

A search prints thread titles, dates, scores, comment counts, and permalinks. An
offline search over a warmed corpus prints the same fields without touching the network:

```console
$ reddit search "index bloat" --subs PostgreSQL --offline --limit 3
## reddit: index bloat
_2 threads · 1 subs · corpus 0.4h · 18 candidate posts · 0 live fetches · 0.0s · local cache_

- **How do you deal with index bloat on large tables?** · r/PostgreSQL · 2026-11-19 · 34pts · 21c
  https://www.reddit.com/r/PostgreSQL/comments/example/how_do_you_deal_with_index_bloat/
  > We run a scheduled reindex during a low-traffic window and keep fillfactor in mind...

- **VACUUM FULL versus REINDEX for a bloated index** · r/PostgreSQL · 2026-11-14 · 12pts · 9c
  https://www.reddit.com/r/PostgreSQL/comments/example/vacuum_full_versus_reindex/
  > VACUUM FULL rewrites the table; REINDEX only rebuilds the index. Which one you want...
```

`ask` opens the top threads and returns the highest-scoring comments verbatim, each with
its score and permalink:

```console
$ reddit ask "index bloat worth fixing" --subs PostgreSQL --offline
## ask: index bloat worth fixing
_1 threads · 21 comments · 2 quotes · 1 subs · 0 live fetches · 0.0s_
_skipped: example2(not cached)_

### 1. How do you deal with index bloat on large tables? - r/PostgreSQL · 2026-11-19 · 34pts · 21 comments
https://www.reddit.com/r/PostgreSQL/comments/example/how_do_you_deal_with_index_bloat/

> [28pts] u/example_user: We run a scheduled reindex during a low-traffic window and keep fillfactor in mind...
```

The `_skipped:_` line lists threads that were not opened and the reason. Nothing is
dropped silently.

`thread` renders the whole tree, nested, with scores:

```console
$ reddit thread 1e5p300 --limit 2
# Post title

r/PostgreSQL · u/example_user · 2026-11-19 · 34pts · 21 comments
https://www.reddit.com/r/PostgreSQL/comments/1e5p300/post_title/

## comments - top 2 of 21

**u/example_user** (28pts) [2026-11-19]
> Comment body, indented by depth.
```

## Install anywhere

```console
# one-shot, no venv
uvx --from git+https://github.com/shattradingle/reddit-rail reddit search "index bloat" --subs PostgreSQL

# persistent
pipx install git+https://github.com/shattradingle/reddit-rail

# from a checkout
pip install .
```

Python 3.10 or newer. Standard library only at runtime. No credentials file, no required
environment variables, no configuration you have to write.

## Commands

| command | what it does |
| --- | --- |
| `reddit search "q"` | keyword search, fanned out over the curated sub list |
| `reddit ask "q"` | search, open the top threads, return the best comments verbatim |
| `reddit pain` | find recent, unsolved, non-promo pain posts verified via `/posts/ids` & `/comments/tree` |
| `reddit thread <url or id>` | one thread: post plus comments, nested with scores |
| `reddit sub <name>` | the newest posts in one sub |
| `reddit warm` | fetch the stalest subs into the local corpus (run it on a timer) |
| `reddit probe` | health-check every provider, write the status artifact |
| `reddit status` | the last run, as recorded |
| `reddit subs` | show, add to, or reset the fan-out list |
| `reddit mcp` | stdio MCP server (see below) |

Flags that matter:

```console
--subs a,b,c      override the sub list; unknown subs register themselves
--window year     hour|day|week|month|year|all
--limit 40        how many threads to return
--offline         answer from the local corpus only, never touch the network
--budget 12       cap the network requests this run
--comment-pool N  comments paged per thread in ask (100 comments per page)
--json            machine-readable output
```

## MCP server

`reddit mcp` speaks line-delimited JSON-RPC over stdio and exposes three tools:
`reddit_ask`, `reddit_search`, `reddit_thread`. Point any MCP client at it:

```json
{
  "mcpServers": {
    "reddit": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/shattradingle/reddit-rail", "reddit", "mcp"]
    }
  }
}
```

The server shares the CLI's SQLite cache, so the same thread is never fetched twice
across a session.

### Agent skill

There is also a `SKILL.md` for agents that support the skills format:

```console
$ npx skills add shattradingle/reddit-rail
```

## Why this exists

Scraping Reddit without credentials runs into the same four problems:

1. `www.reddit.com/search.rss` does not search. Whatever you ask it, it returns r/all
   trending junk. This is the most common cause of a tool that appears to work and
   quietly returns unrelated posts.
2. `www.reddit.com/**.json` returns 403 from any datacenter IP without auth.
3. `search.rss` returns 429 after a handful of requests, and bursts get punished harder.
4. The documented fallbacks such as `api.pullpush.io` have been down for a while.

What works is `arctic-shift.photon-reddit.com`, a public Reddit archive with full post
objects and full comment bodies, no auth. Its one limit: a keyword query must be scoped
to a subreddit or an author. There is no global search.

So `search` fans out over a list of subreddits. That is also what research wants:
r/linux answers a kernel question better than a generic programming sub, and
r/PostgreSQL answers a database question better than either.

```text
       query
         |
         v
   +-------------+   per-sub search    +------------------+
   | sub fan-out | ------------------> | arctic-shift     |
   +-------------+   post + comments   | (no auth)        |
         |                             +------------------+
         |  fallback only                       |
         v                                      v
   +-------------+                       +--------------+
   | reddit rss  |                       | sqlite cache |
   +-------------+                       +------+-------+
                                                |
                                                v
                                    ranked posts, threads, ask
```

## The cache is the point

Every fetch lands in SQLite under `$XDG_STATE_HOME/reddit-rail/`. A repeat question costs
well under a second and zero network requests, so you can ask the same thing twenty times
while narrowing a question, and an archive outage cannot lose work already fetched.
`--offline` refuses the network entirely; `warm` keeps the corpus fresh on a timer.

## Comparison

| | reddit-rail | PRAW | Reddit's API | ad-hoc scrapers |
| --- | --- | --- | --- | --- |
| credentials | none | OAuth app | OAuth app | none |
| works from a datacenter IP | yes (archive) | yes | yes | usually 403 |
| whole comment trees | yes | yes | yes | partial |
| per-request cost | no charge | free tier | paid above free tier | no charge |
| offline cache | yes | no | no | no |
| MCP or agent tool | built in | DIY | DIY | no |
| survives the archive dying | no, see Limitations | yes | yes | no |

PRAW is the right tool if you have an app and want the official API. This is for when
you do not want to make one, or you are on an IP Reddit blocks.

## Limitations

- It depends on a third-party public archive. If Arctic Shift is unavailable, the rail
  loses its primary source and falls back to Reddit's RSS, which does not really search.
  `reddit probe` reports the current state.
- The archive enforces rate limits. A window holds roughly four requests, followed by a
  lockout of about 75 seconds. `search` and `ask` cap their own requests, pace every
  call, persist the reset time, and open fewer threads than requested rather than report
  data they did not fetch.
- Multi-word queries can return a 422 timeout. The tool retries with the longest token
  and prints one line saying it did so.
- Recall depends on the sub list. There is no global search on the archive. A question
  asked in a sub you have not listed is invisible until you name it with `--subs`.
- The archive lags the live site by minutes to hours. Scores and dates come from the
  archive, not from a live Reddit session.
- Removed content often remains visible in the archive. Treat it as a public archive,
  not as Reddit, and do not assume a removed post reflects community consensus.
- The tool is read-only. It does not vote, post, comment, or read private messages.

## Exit codes

`0` ok; `1` nothing found or partial; `2` every provider dead (check `reddit probe`).

## Tests

Offline, fixture-driven, no network and no credentials:

```console
$ pytest -q
64 passed
```

## Licence

MIT. See [LICENSE](LICENSE).
