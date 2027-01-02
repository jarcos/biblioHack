# AGENTS.md

Rules for AI assistants and contributors. The documentation itself starts at
[`docs/README.md`](./docs/README.md); this file only holds what is easy to
break. (Claude Code reads `CLAUDE.md`, which points here.)

## Project

biblioHack is a reverse catalogue, availability tracker and recommender over the
Andalusian public-library OPAC (AbsysNET). FastAPI backend (hexagonal, one module
per bounded context, in `backend/src/bibliohack/`), static Astro frontend, Postgres
with TimescaleDB and pgvector, all on a Synology NAS behind a Cloudflare Tunnel.
The crawler runs in its own container, outside CI.

| Before you touch… | Read |
| --- | --- |
| Anything structural | `docs/architecture/overview.md`, `docs/architecture/decisions.md` |
| Queries, tables, migrations | `docs/architecture/data-model.md` |
| The crawler or its schedule | `docs/architecture/catalogue-ingest.md` |
| Search, relevance, recommendations | `docs/architecture/search-and-recommendations.md` |
| Compose files, CI, the NAS | `docs/operations/deployment.md` |
| Production | `docs/operations/production.md`, `docs/operations/hibernation.md` |

What to work on next: `docs/project/status.md`.

## Documentation

- Markdown in `docs/` is the source. `docs/site/*.html` is **generated: never edit
  it**. After any change, `make docs`; CI fails on a stale site or a broken link.
- One subject, one page, in the present tense. Change the sentence that is no longer
  true; don't append a dated note. Past events go to `docs/project/history.md` or
  `docs/operations/incidents.md`.
- Each change to the project updates `docs/project/status.md`.
- The repository is public: no addresses, accounts, private emails or keys.

## Engineering standards (portfolio-wide)

These apply to every project in the portfolio. Canonical copy lives in
`~/Sites/hq/ESTANDARES.md`; this section is the repo-local copy so an agent
working inside the repo doesn't need it. If they diverge, the canonical one wins.

**TDD — the test comes first.**
- No production code without a test that asked for it first. Red → green →
  refactor. The test and the implementation land in the same commit, but the
  test was written first and was seen to fail.
- A test describes behaviour, not implementation. If a behaviour-preserving
  refactor breaks the test, the test was wrong.
- A reported bug starts with a test that reproduces it. Never "fix now, test
  later".
- Green before committing, always. Red doesn't get committed.

**DDD — domain first and isolated.** Already the shape of this repo: bounded
contexts (`docs/architecture/overview.md`) over `domain` / `application` /
`infrastructure` / `interfaces`. The rules that are easy to break:
- Dependencies point inward. `*/domain/` imports no FastAPI, no SQLAlchemy, no
  httpx, nothing from `infrastructure`.
- A context doesn't reach into another context's tables — it asks through an
  interface.
- Invariants live in entities and value objects, not in controllers. No anemic
  models.
- Every external API and vendor SDK sits behind an interface this project owns
  (anti-corruption layer), so a vendor change touches one adapter.

**SOLID — all five.**
- **S**ingle responsibility: one reason to change per class.
- **O**pen/closed: extend by adding, not by editing what already works.
- **L**iskov: any implementation of a port substitutes for another.
- **I**nterface segregation: narrow ports. Three one-method interfaces beat one
  of ten.
- **D**ependency inversion: high-level modules depend on abstractions; concrete
  implementations are wired in infrastructure.

**Coverage — a ratchet, not an aspiration.**
- The floor is `fail_under = 82` in `backend/pyproject.toml`, measured with
  **branch** coverage. Real number today is **83.09%** (664 tests, 26-08-2026);
  the floor sits one point below on purpose, so a refactor that adds a
  defensive branch doesn't go red for the wrong reason. It only goes up.
  Lowering it is an explicit decision with its own commit and a written reason.
- **New code: 100%.** The global floor is the ratchet for old debt; there's no
  excuse for what gets written today.
- Exclusions are listed **by name with a written reason** in
  `[tool.coverage.run] omit`. No wildcards.
- Coverage is not a substitute for assertions. A test that executes a line
  without asserting anything raises the number and buys false confidence.
- **`pytest` can fail with every test green** if coverage drops below the
  floor. That's a red, not a pass.

## Rules that came from incidents

The stories are in `docs/operations/incidents.md`.

**Deploying**
- A green CI is not a green deploy, and a healthy container is not a working
  database. Check the `deploy` job, then **count rows, not tables**.
- `/healthz` is liveness and never touches the database. If you change the shape of
  `/catalog/browse` or `/catalog/search`, change `infra/monitoring/uptime/` too.
- The Postgres volume mounts at `/home/postgres/pgdata`. Anywhere else, it starts
  empty and looks healthy.
- No fixed IP addresses: `NAS_BIND_IP`, in the NAS's `.env`.
- Every service has a `mem_limit`. Limit CPU with `cpuset`, never `cpus`.
- On the NAS, start the stack through `infra/deploy/compose.sh`, so a push or a manual
  start doesn't wake a hibernated system.
- Alert rules are installed by hand. Run `make monitoring-check` first.

**Migrations and the crawler**
- A new table about readers goes in `API_ACCESS` (`ops/domain/database_access.py`): the API
  is not the owner and can't write to it otherwise.
- Every schema change has an Alembic revision and changes `EXPECTED_SCHEMA_REVISION` in
  the same commit.
- **CI never rebuilds the crawler. Rebuild it after every migration**, or its jobs
  refuse to run. Never with `--remove-orphans`: it would delete the other containers.
- Indexes on tables the crawler writes: `CONCURRENTLY`, in an autocommit block, and with
  `ONLINE = True`. Mark nothing else as online.

**Queries**
- Never read the latest status from `availability_snapshots` in a request: use
  `copy_latest_status`, and the cached cubes for counts.
- Measure vector distance with `cosine_distance_to`, and order by nothing else.
- What must be fast has to fit in `shared_buffers`. In its `shared_preload_libraries`,
  `timescaledb` goes first.

**Outside services**
- **Be a good OPAC citizen: never raise `CRAWL_RATE`** (1 request per second). It is a
  public library system and its terms forbid overloading it.
- Before changing the embedding provider, `bibliohack catalog embed-check`.

**Tracing**
- Keep `opentelemetry-instrument` in the `CMD` of `infra/backend.Dockerfile`, and the
  OpenTelemetry packages in `backend/pyproject.toml`. A new HTTP client or driver needs
  its own instrumentation package to be traced.

## Conventions

- **Ship workflow:** commit and push to `main`; CI checks everything and then deploys
  to the NAS. Never deploy on red.
- **Gate:** `make check`, described in `docs/operations/development.md`.
- New routes called by the frontend go under `/api/*`; the tunnel sends the rest to the
  static site.
- Code, commits (Conventional Commits) and technical docs are in English; the product
  is in Spanish.

## El commit pasa por `herramientas/commit-en-verde.sh` (31-08-2026)

Único camino al commit para un agente en este repo. Comprueba, por este orden:
identidad de git, que la rama es `main`, **qué entra exactamente en el commit**
(`git diff --cached --stat`, impreso siempre), que no hay basura ni ficheros de
más de 1 MB, y **corre la puerta antes de commitear** — no después, porque un
commit deshecho a mano a las 3 de la mañana no lo deshace nadie.

La puerta la declara el repo en `.puerta`, en la raíz: una línea, `make check`.
Si el fichero falta o está vacío, el guion **para**: no se adivina un comando.

El guion es una **copia idéntica** de `hq/plantillas/commit-en-verde.sh` y
`hq/comprobar-cartera.sh` comprueba que no ha derivado. Si hay que cambiarlo,
se cambia en `hq` y se re-copia; tocarlo aquí solo hace que el verificador de
la cartera se ponga rojo, que es exactamente para lo que está.
