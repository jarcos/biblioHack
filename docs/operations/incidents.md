---
title: "biblioHack — Incidents"
h1: "Incidents"
tagline: "What broke, why, and the rule each one left"
---
Newest first. The rules are also where they apply: `AGENTS.md`,
[Deployment](deployment.md) and [Data model](../architecture/data-model.md#rules-for-queries).

## 2026-12-14 → 2027-01-01 · No copy outside the NAS, unnoticed

The dump had grown to 6 GB and no longer fitted in the free 10 GB of the outside storage,
so each upload was skipped from 2026-12-16 on. On 2026-12-28 the copies were paused by
hand for the hibernation, and their metrics set aside, which also silenced the alerts.
`make wake` resumed neither: the live system had no new copy, on the NAS or outside, until
José asked on 2027-01-01. No data was lost.

**Rules.** What is paused by hand has to be on the wake-up checklist. Switching off a
metric switches off its alert. Storage with a fixed limit needs a check of growth.

## 2026-12-19 → 12-30 · Catalogue down for 11 days, unnoticed

The NAS changed its LAN address, `NAS_BIND_IP` kept the old one and Postgres couldn't
start. Browse and search answered 500 while `/healthz` said `ok`, and hibernation had
silenced the alerts. No data was lost. The NAS now has a fixed address.

**Rules.** Liveness is not «the site works». Something outside the NAS must check the
catalogue itself, and never be silenced.

## 2026-12-12 · A migration blocked by the crawler, then by the clock

Migration `0025` created an index and dropped another in one transaction; it deadlocked
with a crawler write. Done concurrently, it then outlasted the deploy job, which was
cancelled and left a half-built index. It later waited behind about 100 forgotten cover
queries: each had used `NOT IN` against a long list, never finished, and stayed in
Postgres after its job was killed.

**Rules.** Indexes on tables the crawler writes are built concurrently and in the online
phase. `NOT EXISTS`, not `NOT IN`. Killing a job doesn't kill its query.

## 2026-12-12 and 13 · Semantic search at 5–50 s

A large migration, and then a file copy to the NAS, pushed the vector index out of the
system's cache. **Rule.** What must be fast lives in `shared_buffers`, sized for it and
loaded on each deploy.

## 2026-09-30 → 11-26 · Crawler failing for 57 days, unnoticed

Migration `0024` dropped a column. CI deployed the API and the migration, but nobody
rebuilt the crawler, so its old code failed on every write: no new records, no
availability, no relevance, no embeddings. Discovery kept moving, so nothing looked
stopped. 73,153 tasks were recovered with `requeue-failed`.

In the same period Hugging Face ended its free credits and every embedding call answered
`402`; the job only logged «batch failed».

**Rules.** After any migration, rebuild the crawler. Jobs now refuse to run on an
unexpected schema, and alerts look at the data, not at exit codes. A hosted service can
stop being free without notice.

## 2026-09-28 · Discovery stuck for months, reporting success

The OPAC renamed its «Siguiente» button to «Página Siguiente». The parser found no next
page and returned zero titles without an error. **Rule.** An empty result where there
should be more is a warning.

## 2026-08-26 · The site came up on an empty database

The first deploy in six weeks carried two old, undeployed changes. A fixed IP address no
longer matched the NAS, so containers stayed in `Created`. And the Postgres volume was
mounted where the image doesn't look, so it created an empty database: healthy, 200 on
every page, all tables, no rows. The real data was intact on disk.

**Rules.** Count rows, not tables. No fixed addresses. After weeks without deploying,
compare what will change first. `Created` is not `Exited`.

## 2026-07-03 → 07-14 · Growing pains

- **Hung browser.** A page load never returned and blocked every job behind it, for up to
  85 hours. Each page and each command now has a time limit.
- **NAS at 100 % CPU.** The browser started even when it wasn't needed. It is now started
  on demand, and the container uses two cores.
- **Matching at 30 minutes.** `similarity(…) >= 0.5` can't use an index. With the `%`
  operator it takes 4 minutes.

## 2026-05-29 · Accents broken in the first crawl

The source declares one encoding and sends another. Fixed in the gateway before the large
crawl. **Rule.** Look at real rows before scaling up.
