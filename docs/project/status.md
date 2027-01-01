---
title: "biblioHack — Status"
h1: "Status"
tagline: "What runs by itself, what is next, what is deferred — 1 January 2027"
---
Every change to the project updates this page: when something is done, its line moves to
[History](history.md). The live figures are in the crawl dashboard in Grafana.

## Where it stands

The system is live and awake, at a maintenance pace, and has no regular visitors yet. All
planned milestones up to the full crawl are done.

| | |
| --- | --- |
| Records | 1,715,518 (2027-01-01) |
| With embedding | about 900,000, 52 % (2026-12-31), 500 more a day |
| Libraries with coordinates | 571 of 573 |
| Database schema | `20261213_0029` |

## Next

1. **Semantic search is slow after waking**: 7.5–9.5 s for new queries on 2026-12-31,
   against a median of 1.2 s on 12-18. Most of it is in the database. Cause not confirmed.
   Each page now reads about 20 records instead of 200. Still to do: measure it, and see
   with `EXPLAIN (ANALYZE, BUFFERS)` whether `record_relevance` and the indexes of
   `copies` also need loading after a restart.
2. **Publish chat and recommendations P2–P4.** Developed apart, not on `main`. Before
   that: review the new `/privacy` text, choose a paid model for the chat, and try it with
   a real model. It brings migrations `0030` and `0031`, so the crawler must be rebuilt.
   [Design](../architecture/search-and-recommendations.md#next-closing-the-loop).
3. **Retry temporary crawl failures.** `ScrapeOneTask` sets `next_retry_at`, but the
   worker only claims `discovered` tasks, so an OPAC hiccup becomes a permanent failure.
4. **Rebuild the crawler**, so that its killed jobs stop leaving their query running. The
   fix is in the code it shares with the API.
5. **Open Library ratings.** Only 3 collected, so that part of the canon boost does
   nothing. `enrich-ratings` isn't in the crontab either.

## To decide

From the architecture review of 2027-01-01:

- **A copy of the database outside the NAS.** The documented `pg_dump` copies are on the
  same machine as the database. The availability history can't be crawled again.
- **Remove MinIO.** Nothing uses it, and it takes up to 1 GB of memory and two open ports
  on the LAN.
- **A database user for the API without ownership.** The API, the crawler and the
  migrations share the owner, so a flaw in the API could drop tables.
- **Password hashing off the event loop.** The API is one process, and each login stops it
  while the hash is computed. Worth doing once there are readers.

Also open:

- **Google Books covers.** The code stores them; the original decision was to link to them
  only, because of Google's terms. Either stop storing them or change the decision.

## Deferred

| What | Until |
| --- | --- |
| Return to a faster crawl | There are visitors. Steps in the header of `infra/crawler/crontab` |
| Shelf import from StoryGraph | Someone asks |
| Traces in the crawler and the import worker; filling `scrape_log` | Task states and metrics fall short |
| Rate limits at Cloudflare | There is abuse |
| Filter by the author's country | Needs an authority source (BNE or Wikidata) |
| Mobile app | After the web has readers |
| [MARC dump request](marc-dump-request.md) to the network | José sends it. Worth less now that the crawl is complete |
