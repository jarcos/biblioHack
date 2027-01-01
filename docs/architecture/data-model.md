---
title: "biblioHack — Data model"
h1: "Data model"
tagline: "Tables, triggers, indexes and migrations"
---
One PostgreSQL 16 database holds the relational data, the availability time
series (TimescaleDB), the vectors (pgvector) and the full-text index. The image
is `timescale/timescaledb-ha:pg16`. The exact columns are in each context's
`infrastructure/postgres/models.py`; this page explains what each table is for.

## Tables

### Catalogue

| Table | One row per | Notes |
| --- | --- | --- |
| `bibliographic_records` | Book | `titn` is the OPAC's permanent id. Holds `audience`, `literary_form`, `genre`, the `embedding` and the generated `fts` column |
| `contributors`, `isbns`, `subjects` | Value of a record | `authors_text` on the record is a copy for search. `isbns` is also indexed by ISBN, to find who shares one |
| `record_relevance` | Record | `score` in [0,1] and its `components`. Apart from the record so the nightly rewrite doesn't touch the record's indexes |
| `canon_seed` | Classic worth having | From Wikidata and award lists, with its match and its state in the OPAC |
| `covers` | ISBN | Metadata and provenance; the image itself is a file |

### Copies and availability

| Table | One row per | Notes |
| --- | --- | --- |
| `branches` | Library | Key is the OPAC branch code. Address and coordinates are filled by geocoding |
| `copies` | Physical copy | Upserted, never deleted and reinserted, so its history survives |
| `availability_snapshots` | Observation of a copy | Hypertable, append-only: `available`, `loaned`, `reserved`, `unavailable`, `unknown`, plus the due date |
| `copy_latest_status` | Copy | Latest status, kept by a trigger. **Every request reads this, never the snapshots**; the one exception is the due date of a copy on loan, read by its exact key |

### Crawl

| Table | One row per | Notes |
| --- | --- | --- |
| `scrape_tasks` | TITN | The queue and its [state machine](catalogue-ingest.md#states-of-a-task) |
| `discovery_cursors` | Query being walked | Lets discovery resume where it stopped |
| `scrape_log` | Request | Exists, but nothing writes it yet |

### Users

| Table | One row per | Notes |
| --- | --- | --- |
| `users` | Account | Argon2id password hash, `email_verified` |
| `email_verification_tokens`, `password_reset_tokens` | Token | Only the hash is stored |
| `user_followed_branches` | Library a user follows | `position` is the order; the first one is «your library» |
| `shelf_entries` | Book on a user's shelf | `matched_record_id` links to the catalogue, or is null |
| `import_jobs` | CSV upload | State and counts that the web polls |
| `recommendations` | Cached suggestion | Keyed by `cache_key` |
| `recommendation_feedback` | Button press | The latest signal per record wins |

Everything that belongs to a user is deleted with the user (`ON DELETE CASCADE`).

## Triggers

- `bibliographic_records` insert → a row in `record_relevance`. Readers can use
  an `INNER JOIN`, which lets `/browse` walk the score index.
- `availability_snapshots` insert → `copy_latest_status`, newest observation wins.

## Indexes that matter

| Index | Serves |
| --- | --- |
| HNSW on `embedding::halfvec(1024)` | Every nearest-neighbour query. Half precision: about a third of the size of the float index it replaced |
| GIN on `fts` (`spanish_unaccent`) | Keyword search without accents |
| Trigram GIN on title and authors | Fuzzy matching of shelves and canon, with the `%` operator |
| `record_relevance (score desc)` | Default order of `/browse` |
| `(title, titn)`, `(pub_year desc nulls last, titn desc)` | The other two orders |
| `scrape_tasks (status, priority, titn)` | Claiming the next task |

## Rules for queries

Each one comes from an [incident](../operations/incidents.md) or a measurement.

- **Distance goes through `cosine_distance_to`** (`knn_sql.py`). Postgres uses an
  expression index only for that same expression. Order by the distance and
  nothing else; break ties in an outer query.
- **Fuzzy matching uses the `%` operator**, through `trgm_match.py`. Comparing
  `similarity(…) >= 0.5` reads the whole table.
- **Use `NOT EXISTS`, not `NOT IN`**, against a large list.
- **API sessions have a 30 s `statement_timeout`** and answer 503 when it fires.
  A query that must run longer raises its own limit inside its transaction.
  Crawler sessions have none.
- **Postgres drops a query whose client is gone.** Every session checks it each 10 s
  (`client_connection_check_interval`, set in `shared/infrastructure/db.py`), so a job
  that is killed doesn't leave its query running.

## Migrations

Alembic revisions are in `backend/alembic/versions`, one per schema change. The
current head is `20270101_0031`.

- **Blocking** revisions run inside the deploy job.
- **Online** revisions (`ONLINE = True`) only build or drop indexes
  `CONCURRENTLY`. They run in a separate container that outlives the deploy job.
- Every migration changes `EXPECTED_SCHEMA_REVISION`
  (`shared/infrastructure/schema_revision.py`) in the same commit; a test checks
  it. The crawler refuses to work on a database it doesn't expect, so it has to
  be rebuilt afterwards. See [Deployment](../operations/deployment.md#migrations).

## Memory

Vector search is fast only while its data stays in `shared_buffers` (6 GB in
production): the vector index (2.2 GB), the records table (1.2 GB) and
`copy_latest_status` (1 GB). Each deploy loads them with `bibliohack ops prewarm`.

The full vectors (4.7 GB, in TOAST) don't fit, and **Postgres reads one for every
neighbour a query returns**: it takes the distance from the row, not from the index,
even if the query doesn't select it. That is about two random reads of 13 ms each from
the NAS's disks, so ask for as few neighbours as possible. `prewarm` also loads the
index of that TOAST (58 MB), which was a third of those reads.

**Keyword search** reads the relevance of every record tied in rank. The primary key of
`record_relevance` carries the score (`INCLUDE`), so that index is all it reads, not the
731 MB table. This works while the visibility map is up to date: the nightly recompute
rewrites every row, and autovacuum repairs the map a few minutes later. `prewarm` loads
that index, the text index and the scope index (290 MB).

In all, `prewarm` loads 4.9 GB. The other 1.1 GB of `shared_buffers` holds what
searches use most, mainly `copies` and its indexes (1.4 GB), which don't fit whole.

When the index grows, `shared_buffers` has to grow with it, which is why the
embedding job runs at a low daily rate.
