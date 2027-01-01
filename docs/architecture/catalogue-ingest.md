---
title: "biblioHack — Catalogue ingest"
h1: "Catalogue ingest"
tagline: "From the public OPAC to a classified record with its copies and cover"
---
## The source

The RBPA runs on AbsysNET, by Baratz. There is no usable public API or MARC dump
for Andalucía, so the mirror is built from the public OPAC pages.

- **TITN** is a sequential integer and a permanent link (`?TITN=N`). Every record
  has one. The highest known one was 2,686,623 in November 2026.
- **Expert queries** (`xsqf99`) select by field, for example `(@fepu>=2024)` for
  publication year or `(<isbn>.t020.)` for an ISBN.
- **Searches are network-wide.** The branch parameter `SUBC` only changes what is
  displayed, so no query is limited to a province.
- **Record pages don't need JavaScript.** The first request returns a redirect to
  an address with a session token; that token then serves every other record.

## The fetcher

`catalog/infrastructure/absysnet/` holds the gateway, the URL builder, the parser
and the throttle.

1. Plain HTTP (`SCRAPER_HTTP_FIRST`), about one second per record.
2. If the page has an unexpected shape, a headless browser (Scrapling with
   Patchright Chromium), started only when needed and limited to 120 s per page.

Both go through the same limiter: **one request per second** (`CRAWL_RATE=1.0`).
The terms of use of the source forbid overloading it, so this is a compliance
limit, not a tuning knob. The `User-Agent` identifies the project.

The gateway also repairs the source's mixed encoding. The parser reads the record,
its copies and their status in one pass.

## The jobs

The crawler container runs supercronic with `infra/crawler/crontab` (UTC).
`infra/crawler/run-job.sh` wraps each job with a lock, a time limit and the
schema check.

| Job | When | What it does | OPAC |
| --- | --- | --- | --- |
| `discover_worker` | Daily 02:00 | Finds new titles (`@fepu>=2024`), then fetches everything queued | yes |
| `relevance` | Daily 04:00 | Recomputes the score of every record | no |
| `covers` | Daily 05:15 | Resolves covers for new ISBNs | no |
| `embed` | Daily 05:45 | Embeds 500 records, most relevant first | no |
| `refresh` | Daily 14:00 | Re-reads the 300 records whose availability is oldest | yes |
| `shelf_resolve` | Daily 17:00 | Looks for readers' books that are not in the mirror | yes |
| `backlist` | Mondays 10:00 | Checks for higher TITNs and queues them | yes |
| `canon_resolve` | Wednesdays 10:00 | Looks for classics that are not in the mirror | yes |
| `canon_seed` | Monthly, day 1, 05:00 | Refreshes the list of classics | no |
| `health` | Every 10 minutes | Writes the metrics that the alerts read | no |

This is a **maintenance pace**, in place since 2026-12-31: the full sweep of the
catalogue ended on 2026-09-21 and only about a hundred records a day are new. At
300 records a day availability is a sample, not a full daily picture. The header
of the crontab explains how to return to the faster pace.

Jobs that touch the OPAC share one lock. `discover_worker` waits for it; the
others skip their turn. Limits per run (`WORKER_MAX`, `REFRESH_MAX`…) are in
`docker-compose.crawler.yml`.

## Discovery

- **New titles**: an expert query by publication year, paged with a cursor that
  survives restarts.
- **Backlist**: walks the TITN numbers, whatever the year. It is complete; now it
  only looks for numbers above the last known one. It queues at a lower priority
  (500 against 100) so new titles always go first.
- **On demand**: `shelf_resolve` and `canon_resolve` ask the OPAC about a given
  book, by ISBN and then by title and author. If the network holds it, its TITN
  is queued. If not, nothing is created: the mirror never contains a book that no
  library has. A miss on a shelf book is retried after 30 days.

## States of a task

```
discovered ──► parsed ──(availability due)──► read again ──► parsed
     │
     ├──► not_found          the number doesn't exist
     ├──► skipped_non_book   magazine, CD, DVD, audiobook
     ├──► failed             error while fetching, parsing or saving
     └──► tombstoned         retired by hand
```

Workers claim tasks with `FOR UPDATE SKIP LOCKED`, by priority and then TITN. Each
record is saved in its own savepoint, so one bad page doesn't stop the run.

Known gap: a failed task gets a retry time, but nothing claims it. Use
`bibliohack catalog requeue-failed --error-prefix "…"` (see
[Status](../project/status.md)).

## Classification: tag, don't discard

Only the media type is filtered on entry (books). Everything else is kept and
tagged, and the tags decide what is shown by default: **adult literature**.

| Tag | Values | Read from |
| --- | --- | --- |
| `audience` | adult, youth, children, unknown | Shelf mark of the copies, then the classification number (CDU) |
| `literary_form` | literary, nonfiction, unknown | The same |
| `genre` | narrative, poetry, drama, comic, others | CDU |

When the signals disagree, adult wins over children and literary over non-fiction.
`unknown` stays visible. The rules are in `catalog/domain/literary_profile.py` and
can be applied again without crawling.

## Canon: classics worth having

A list of notable works (`canon_seed`) from Wikidata, plus a hand-kept list of
award winners. It does two things:

1. **Ranking**: a record that matches gets a small boost, never a penalty for the
   rest (see [Relevance](search-and-recommendations.md#relevance)).
2. **Acquisition**: unmatched classics are looked up in the OPAC, as above.

Matching everywhere (canon and shelves) is ISBN-13 first, then title and author
by trigram similarity (at least 0.5 and 0.3).

## Covers

Covers are resolved by a job, never while reading the OPAC or serving a page.

- Sources in order: Open Library, then Google Books. If neither has it, the web
  draws a typographic cover.
- A volume of a collection lists two ISBNs, its own and the collection's. The cover of
  an ISBN that other titles also have is not shown on those records.
- Images are converted to WebP and named by their SHA-256, so equal covers are
  stored once and the address can be cached for ever.
- They live in a folder shared with the API, which mounts it read-only. Another
  store (MinIO, S3) would be a new adapter of the `CoverStore` port.
- Each cover keeps its source and licence, so one source can be removed.
- **The code stores Google Books images**, while the original decision was to
  link to them and never keep a copy. It is an open point in
  [Status](../project/status.md).

## Embeddings

Title, subtitle, authors, subjects and publisher go through BGE-M3 (1024 dimensions), hosted
by OpenRouter. `EMBEDDING_PROVIDER` chooses the adapter; Hugging Face is the
fallback. Before changing it, run `bibliohack catalog embed-check`: it compares new
vectors with stored ones and fails below a cosine of 0.99.

About 900,000 records (52 %) were embedded by 2026-12-31, the most relevant ones.
The limit is Postgres, not the API: about 3.4 records per second, and an index that
has to fit in memory.
