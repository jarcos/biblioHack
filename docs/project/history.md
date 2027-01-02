---
title: "biblioHack — History"
h1: "History"
tagline: "Milestones and changes by date, newest first"
---
One line each. The detail is in the commits; outages are in
[Incidents](../operations/incidents.md). The repository's history was rewritten on
2026-12-30, so commit hashes quoted before that date no longer exist.

## Milestones

| Milestone | Done |
| --- | --- |
| M0 Foundations: scaffold, Compose, CI | 2026-05 |
| M1 Catalogue: crawler, parser, search without accents | 2026-05-29 |
| M6 Public deploy on the NAS | 2026-05-30 |
| M6.5 Automatic deploy from CI | 2026-05-31 |
| M2 Availability history and autonomous crawler | 2026-06-03 |
| M2.5 Covers | 2026-06 |
| M3 Semantic search · M4 Goodreads import | 2026-06-08 |
| Identity: accounts, GDPR, per-user shelves · M5 Recommender | 2026-06-10 |
| Navigator (`/browse`) | 2026-06-12 |
| Relevance | 2026-06-16 |
| Canon | 2026-06-21 |
| Libraries | 2026-06-22 |
| Design refresh | 2026-07-03 |
| M7 Crawl of the whole network | 2026-09-21 |

## Changes

| Date | Change |
| --- | --- |
| 2027-01-02 | The API and the import worker use a database role that owns nothing and writes only readers' data |
| 2027-01-02 | MinIO removed: nothing used it |
| 2027-01-02 | Full restore rehearsed from the copy in Cloudflare R2; the procedure is in the runbook |
| 2027-01-01 | Nightly copies resumed after the hibernation; the copy outside the NAS goes to Cloudflare R2, weekly |
| 2027-01-01 | Drawn covers fit the title whole at every size, from the search results to the record page |
| 2027-01-01 | Recommendations: the list is filled again, and leaves out books read in another language; cards show the title alone |
| 2027-01-01 | Recommendations: two books per author at most, better written reasons; the cover of a collection no longer stands for its volumes |
| 2027-01-01 | Recommendations go by work: one edition of each, none of a book on the shelf; «Ya lo he leído» button |
| 2027-01-01 | Semantic search asks for the neighbours of its page, not 200: each one cost two disk reads, 5 s in all for a new query |
| 2027-01-01 | Keyword search reads the relevance from an index, kept in memory; hybrid search reads only the records it shows |
| 2027-01-01 | Recommendations use the vector index: a new list took more than the 30 s allowed and failed |
| 2027-01-01 | Crawler rebuilt: its abandoned queries stop too |
| 2027-01-01 | Architecture review: spending limit on paid searches, fewer reads per semantic search and record page, interrupted imports resume, abandoned queries stop, the deploy checks the catalogue |
| 2027-01-01 | Documentation reorganised by subject |
| 2026-12-31 | System woken up; crawler at a maintenance pace; UptimeRobot watches the catalogue |
| 2026-12-30 | Catalogue watch from GitHub; git history cleaned of personal data |
| 2026-12-18 | Hibernation mode; `shared_buffers` at 6 GB; search embeds while it rewrites |
| 2026-12-13 | Half-precision vector index; paid model for query rewriting; `Server-Timing` |
| 2026-12-12 | Facet cubes, sort indexes and `copy_latest_status`: browse from 15 s to under 1 s, «solo disponibles» from 5 minutes to 0.1 s; migrations in two phases |
| 2026-11-26 | Crawler recovered; health metrics, alerts and schema guard; embeddings through OpenRouter |
| 2026-11-06 | Page analytics with Umami |
| 2026-10-23 | «Más como este» uses the vector index |
| 2026-09-30 | Relevance in its own table: the recompute goes from 16 hours to 93 seconds |
| 2026-09-28 | Discovery of new titles unblocked; the backlist looks for new numbers |
| 2026-08-28 | Restore rehearsal |
| 2026-08-26 | Engineering standards and a coverage floor; `commit-en-verde.sh` |
| 2026-07-16 | Feedback buttons in recommendations |
| 2026-07-02 | Records read over HTTP, without a browser: three times faster at the same request rate |
| 2026-06-29 | Availability badge based on the reader's library |
| 2026-06-26 | Libraries can be chosen at sign-up |
| 2026-06-25 | The project covers the whole network, not only Huelva; filters in the address bar |
| 2026-06-24 | Shelf books looked up in the OPAC |
| 2026-06-23 | Query rewriting; recommendations for new readers |
| 2026-06-13 | One browser session per run |
| 2026-06-11 | Hybrid search; shelf re-import; API contract tests |
| 2026-06-04 | Traces with OpenTelemetry |
| 2026-06-01 | Classification by audience and literary form |
