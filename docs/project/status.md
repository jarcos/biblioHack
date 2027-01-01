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

1. **Keyword search is slow the first time**: 0.5–4 s for a new word, 15 s for a very
   common one, against 0.02–0.5 s when repeated. To break ties by relevance it reads
   `record_relevance` from disk, one record at a time, and a common word also reads
   `ix_bibliographic_records_scope`. Proposed: an index on `record_relevance` that
   includes the score, and loading it, the text index and the scope index with
   `ops prewarm`.
2. **Publish chat and recommendations P2–P4.** Developed apart, not on `main`. Before
   that: review the new `/privacy` text, choose a paid model for the chat, and try it with
   a real model. It brings migrations `0030` and `0031`, so the crawler must be rebuilt.
   [Design](../architecture/search-and-recommendations.md#next-closing-the-loop).
3. **Retry temporary crawl failures.** `ScrapeOneTask` sets `next_retry_at`, but the
   worker only claims `discovered` tasks, so an OPAC hiccup becomes a permanent failure.
4. **Open Library ratings.** Only 3 collected, so that part of the canon boost does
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

From the measurements of semantic search of the same day:

- **Moving the database to the NAS's SSD volume.** What is left of a new search's time is
  random reads from the hard disks, 13 ms each: the vectors of the page, its relevance and
  its authors. The SSD is a single disk, so it needs the copy outside the NAS first.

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
