---
title: "biblioHack — Decisions"
h1: "Decisions"
tagline: "What is settled, and why"
---
These are closed. Reopen one with new data, not with a preference, and record the
change here.

## Product and data

| Decision | Why |
| --- | --- |
| Mirror only what the libraries hold | Every record has real copies. External lists (canon, shelves) guide what we look for and never create records |
| The whole network, not one province | Readers choose their libraries; no province is fixed in the code (2026-06-25) |
| Keep the availability history, not just the latest state | Demand is calculated from it |
| Tag children's books and non-fiction, don't discard them | Tags can be corrected without crawling again. Only the media type is filtered on entry |
| Reading history comes from imports | No manual diary |
| Open source, public repository | José's choice, confirmed 2026-12-30 |

**Legal basis.** The Junta's portal allows reuse under CC-BY 3.0 ES (Ley 37/2007) if
the text «Información obtenida del Portal de la Junta de Andalucía» is visible and
passed on, the data is not distorted and no logos are used. It is in the footer, the
README and the data export. The terms forbid overloading the service, hence the
limit of one request per second.

## Architecture

| Decision | Why |
| --- | --- |
| Hexagonal modular monolith | One deploy, clear boundaries, adapters that can be swapped |
| One Postgres for data, vectors, text and time series | Fewer parts at home. Qdrant only if the 95th percentile of vector search passes 250 ms and Postgres can't be tuned further |
| Crawler apart from the API and from CI | Its image and its load can't affect the site |
| Static frontend with React islands | Mostly reading; nothing to run but a file server |
| One origin, routed by path | No CORS |
| Sessions in Redis, not JWT | They can be revoked |
| Imports in a worker | A large CSV would block requests |
| Self-hosted on the NAS, behind a tunnel | No cost and no open ports |
| The API doesn't own the database | A flaw in what readers reach can't drop a table or change the catalogue (2027-01-02) |
| Covers in a shared folder, no object store | MinIO was installed for them and never used (removed 2027-01-02) |

## Embeddings and LLM

| Decision | Why |
| --- | --- |
| BGE-M3, hosted | Good Spanish. The NAS lacks the memory to run it. The provider may change, the model doesn't: OpenRouter since 2026-11-26, when Hugging Face ended its free credits |
| The LLM never retrieves | It rewrites queries, explains suggestions and describes the taste of new readers. All of it can fail without breaking a page |
| Free model for what can wait, paid one for query rewriting | A person is waiting (2026-12-13): a median of 0.9 s against 3–32 s |
| Half-precision vector index | The full one didn't fit in memory (2026-12-13) |
| A daily ceiling on paid searches, and keyword search past it | Search is open to anyone; its cost must not be (2027-01-01) |
| Embed 500 records a day | More would push the index out of memory (2026-12-31) |

## Relevance and libraries

Decided 2026-06-15 and 2026-06-29. The code cites some by number.

| Id | Decision |
| --- | --- |
| D1–D5 | Relevance from our own signals: demand first, then holdings, recency and completeness, including the trend. External fame only adds |
| D6–D8 | Follow several libraries; filter strictly by them, widening to the province and to everything |
| D9, D11, D12 | Libraries sorted by distance **in the browser**; the location is never sent. Without it, a searchable list |
| D10 | Branch coordinates from Nominatim |
| D13 | Books on loan stay in the list, by relevance, with their badge |
| D14 | Recommendations favour what can be borrowed nearby |
| D15, D16 | Browse and search use both; in search, relevance only breaks ties |
| D17 | Relevance is computed by the crawler, every night |
| D-A, D-B | Distance is measured from the first library followed, or from the device |
| D-D | 25 km radius by default |
| D-E, D-H | The API returns every library with a copy, without a cut; the browser does the sums |
| D-G | Unknown availability counts as available, and is labelled |
| D-I | «Solo disponibles» means in the reader's library |

## Operations

| Decision | Why |
| --- | --- |
| Push to `main`; CI deploys if everything is green | One person. Never deploy on red |
| A deploy is green only if the catalogue serves | `/healthz` was fine for eleven days without a database (2027-01-01) |
| Maintenance pace for the crawler | The catalogue is complete and there are no visitors yet (2026-12-31) |
| 1 GB of `shared_buffers` while hibernated | José accepted slower reads (2026-12-18) |
| UptimeRobot first, GitHub second, to detect an outage | GitHub skipped most of its scheduled checks (2026-12-31) |

## Ruled out

| Option | Why not |
| --- | --- |
| LibraryThing or OCLC as a signal of fame | Repeats what Wikidata gives; OCLC is paid |
| Discovering the backlist by publication year | Misses records without a year |
| A model trained on the catalogue, or run on the NAS | The catalogue changes; the NAS has no room |
| Checking book titles after the chat writes them | Near matches would hide invented books |
