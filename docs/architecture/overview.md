---
title: "biblioHack — System overview"
h1: "System overview"
tagline: "The planes, the contexts, the stack and the HTTP surface"
---
biblioHack keeps a local, searchable mirror of the public catalogue (OPAC) of
the *Red de Bibliotecas Públicas de Andalucía* (RBPA), records which copies are
on the shelf over time, and recommends books from what a reader has already
read. It covers the eight provinces; each reader follows the libraries they use.
It is live at <https://biblio.josearcos.me>, is a personal project, and is not
affiliated with the Junta de Andalucía.

Scale: about 1.7 million records, 10.8 million copies and an availability series
of some 12 million snapshots (December 2026).

## The two planes

```
                     Cloudflare edge (TLS)
                              │  tunnel, outbound only
        ┌─────────────────────┴─────────────────────┐
        │ /api/* /catalog/* /healthz                │ everything else
        ▼                                           ▼
 ┌──────────────┐                           ┌───────────────┐
 │ api          │                           │ frontend      │
 │ FastAPI      │                           │ static Astro  │
 └──┬────────┬──┘                           └───────────────┘
    │        │ sessions, rate limits, queue
    │        ▼
    │   ┌─────────┐      ┌───────────────┐
    │   │ redis   │◄─────│ import-worker │  Goodreads CSV jobs
    │   └─────────┘      └───────┬───────┘
    ▼                            ▼
 ┌─────────────────────────────────────────┐
 │ postgres 16: TimescaleDB, pgvector, FTS │
 └─────────────────────▲───────────────────┘
                       │  private Docker network
 ┌─────────────────────┴───────────────────┐      ┌──────────────────┐
 │ crawler: supercronic jobs               │─────►│ OPAC (AbsysNET)  │
 │ 1 request/s, off the public path        │      │ Open Library,    │
 └─────────────────────────────────────────┘      │ Wikidata, …      │
                                                  └──────────────────┘
```

Everything runs in Docker on one Synology NAS.

- **Read and serve plane** (`docker-compose.prod.yml`): `postgres`, `redis`,
  `api`, `import-worker`, `frontend`. A green push to `main` deploys it.
- **Crawl plane** (`docker-compose.crawler.yml`): one `crawler` container. It is
  kept apart so that its large image (a browser) can never block a deploy of the
  website, and its load can never slow a request. **CI does not deploy it**: see
  [Deployment](../operations/deployment.md#the-crawler-is-rebuilt-by-hand).

A request from a visitor never triggers a call to the OPAC: the site only reads
the mirror. Postgres listens on the LAN address, never on the tunnel.

The API and the import worker connect to Postgres with a role of their own,
`bibliohack_api`: it reads every table, writes only the tables about readers, and owns
nothing. Migrations, the crawler and the backups use the owner. The policy is in
`backend/src/bibliohack/ops/domain/database_access.py`.

## Bounded contexts

The backend is a modular monolith, hexagonal in each context, under
`backend/src/bibliohack/`.

| Context | Owns |
| --- | --- |
| `catalog` | Records, search and browse, relevance, canon, embeddings, the crawl queue and the OPAC adapter |
| `holdings` | Physical copies, branches and their location, the branches a user follows |
| `availability` | Loan status of each copy over time |
| `covers` | Cover images: resolution, storage, provenance |
| `identity` | Users, sessions, email and password tokens, data export and deletion |
| `reading_history` | Imported shelves, import jobs, matching against the catalogue |
| `recommendations` | Suggestions per user and the feedback on them |
| `ops` | Migrations by phase, the API's database role, schema guard, health metrics, index prewarm |
| `shared` | Settings, database session, logging, rate limiter, base types |
| `interfaces` | Composition root: the FastAPI app and the `bibliohack` CLI |

Inside a context:

```
domain          entities, value objects, rules. Imports no framework
application     use cases and ports (the interfaces it needs)
infrastructure  adapters: Postgres, HTTP clients, Redis, LLM
interfaces      FastAPI routers and CLI commands
```

Dependencies point inward: `domain` ← `application` ← `infrastructure` and
`interfaces`. Every external service sits behind a port, and most have a null or
fallback adapter, so a missing key or a provider outage degrades a feature
instead of breaking it. A test (`backend/tests/shared/test_architecture.py`) checks the
direction of every import and lists the few old exceptions by name.

Contexts refer to each other's records by id. `catalog` is the one most others
depend on (matching, search, embeddings). There is no event bus: jobs are
scheduled or queued explicitly.

## Stack

| Part | Choice |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2 async + asyncpg, Alembic, Typer, `uv` |
| Jobs | supercronic for the crawler, Dramatiq + Redis for shelf imports |
| Database | PostgreSQL 16 with TimescaleDB, pgvector, `pg_trgm`, `unaccent`, `pg_prewarm` |
| Scraping | `httpx` first, Scrapling with Patchright Chromium as fallback, `selectolax` to parse |
| Frontend | Astro 5 static output, React 18 islands, TanStack Query, Tailwind, Zod, `pnpm` |
| AI | BGE-M3 embeddings (1024 dimensions) and LLM calls, both through OpenRouter |
| Observability | OpenTelemetry → shared collector → Grafana Tempo and SigNoz; Prometheus alerts; Umami for page analytics |
| Infrastructure | Docker Compose, Synology NAS, Cloudflare Tunnel, GitHub Actions over Tailscale |

## Frontend

`frontend/src` is a static Astro site; the interactive parts are React islands.
There is no server rendering, so pages that need a session check it in the
browser (`AuthGate`).

| Folder | Contents |
| --- | --- |
| `pages/` | Routes: home and search, `/browse`, `/record`, `/shelf`, `/recommendations`, `/account`, the auth pages, `/privacy`, `/terms` |
| `components/` | React islands; `auth/` and `ui/` inside |
| `lib/` | Framework-free rules: browse filters ↔ URL, availability, literary scope |
| `infrastructure/` | API clients with Zod schemas, analytics |

`PUBLIC_*` variables are fixed at build time.

## HTTP surface

The full schema is served by the API at `/docs`.

| Route | Purpose |
| --- | --- |
| `GET /healthz`, `GET /version` | Liveness. **Does not touch the database** |
| `GET /api/status` | Whether the data is frozen ([hibernation](../operations/hibernation.md)) and semantic search is on |
| `GET /catalog/search` | `mode=keyword\|semantic\|hybrid`, `scope`, `library_scope`, `rewrite` |
| `GET /catalog/browse`, `GET /catalog/authors` | Faceted navigator and author lookup |
| `GET /catalog/records/{titn}`, `…/similar` | Record page and «más como este» |
| `GET /catalog/covers/{sha256}.webp` | Cover images, immutable |
| `/api/auth/*`, `/api/account*` | Register, verify, login, logout, password reset, export, delete |
| `/api/shelf`, `/api/shelf/import*` | Shelf and CSV import |
| `/api/recommendations*` | Suggestions and feedback |
| `/api/branches`, `/api/me/branches` | Libraries and the ones a reader follows |

New routes that the frontend calls go under `/api/*`. The tunnel sends any other
unknown path to the static site, and the browser then fails with
`Unexpected token '<'`.
