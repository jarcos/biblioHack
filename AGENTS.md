# AGENTS.md

Guidance for AI assistants and contributors working in this repo.
`docs/design/architecture.md` is the full design; this file captures conventions
that are easy to break. (Claude Code reads `CLAUDE.md`, which points here.)

## Project

biblioHack is a reverse catalogue + availability tracker + recommender that
mirrors the Andalusian public-library OPAC (AbsysNET). Python/FastAPI backend
(hexagonal/DDD — `catalog`, `holdings`, `availability`, `covers` bounded
contexts under `backend/src/bibliohack/`, with `domain` / `application` /
`infrastructure` / `interfaces` layers), Astro frontend, Postgres
(TimescaleDB + pgvector + `spanish_unaccent` FTS). Deployed on a Synology NAS
behind a Cloudflare Tunnel. The crawl/worker plane runs off the public API in
an on-NAS `bibliohack-crawler` container (supercronic-scheduled; at a
maintenance pace since 2026-12-31: daily cursor-advancing `discover`+`worker`,
daily `refresh`; the timetable is `infra/crawler/crontab`). Green pushes to
`main` auto-deploy to the NAS via CI.

## Docs layout — read this before editing docs

- **Markdown is the single source of truth; the HTML site is generated.**
- `docs/design/*.md` — canonical design & milestone docs (architecture,
  identity-milestone, relevance-and-libraries). Machine-readable.
- `docs/ops/*.md` — operational references (infra). `docs/outreach/` — drafts.
- `docs/site/_src/*.md` — sources for the human-only pages (index, kanban,
  pending-and-ops), authored as Markdown (raw HTML allowed for layout bits).
- `docs/site/*.html` — **generated build artifacts; never edit by hand.**
- `README.md` (root) is the GitHub front door; `AGENTS.md` (this file) is the
  agent/contributor doc.

**Workflow:** edit the `.md`, then run `make docs` to regenerate the site
(`tools/build_docs.py`). CI regenerates and fails on any diff, so a stale
`docs/site/` cannot be committed.

## APM / tracing — keep this in mind

The production `api` is instrumented with **OpenTelemetry** (live since
2026-06-04). `infra/backend.Dockerfile`'s runtime CMD runs uvicorn under
`opentelemetry-instrument`, which auto-instruments **FastAPI + asyncpg**. It is
a **no-op unless the `OTEL_*` env vars are set** (only `docker-compose.prod.yml`
sets them), so local/dev/test runs are unaffected. When changing things:

- Do **not** unwrap or replace the `opentelemetry-instrument …` CMD in
  `infra/backend.Dockerfile` without preserving the instrumentation.
- Keep the OTel deps in `backend/pyproject.toml`: `opentelemetry-distro[otlp]`,
  `opentelemetry-instrumentation-fastapi`, `opentelemetry-instrumentation-asyncpg`.
- New outbound integrations (HTTP clients, other drivers) are **not** traced
  automatically — add the matching `opentelemetry-instrumentation-*` package if
  you want spans for them.
- Traces export via OTLP to a shared collector on the NAS (→ Grafana Tempo +
  SigNoz), reached over the external `tunnel` Docker network. Details in
  `docs/design/architecture.md` §10.
- The crawl/worker plane is **not** OTel-instrumented yet; crawl health comes
  from the `scrape_tasks` status histogram + `last_error`.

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

**DDD — domain first and isolated.** Already the shape of this repo: four
bounded contexts (`catalog`, `holdings`, `availability`, `covers`) over
`domain` / `application` / `infrastructure` / `interfaces`. The rules that are
easy to break:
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

## Deploy traps — read before touching `docker-compose.prod.yml`

- **The Postgres volume mounts at `/home/postgres/pgdata`, not
  `/var/lib/postgresql/data`.** `timescale/timescaledb-ha:pg16` sets
  `PGDATA=/home/postgres/pgdata/data`, and `/home/postgres/pgdata` is a real
  directory, not a symlink. Mount anywhere else and the bind is **inert**:
  Postgres writes into the container's writable layer, which dies on recreate.

  This cost the whole database on 2026-08-26. The destination had been changed
  on 2026-08-12 and sat undeployed for two weeks, because there were no deploys
  in between. The container that had been up for six weeks still had the good
  mount, so nothing looked wrong. The first deploy applied the change, Postgres
  found an empty `PGDATA`, ran `initdb`, and the site came back up serving
  nothing. The real 7.4 GB were on the NAS the whole time, untouched, with
  nobody reading them.

- **A healthy container is not a working database.** `docker ps` said
  `healthy`, every endpoint returned 200, and every table existed — because
  `initdb` plus Alembic recreates the *schema*. **Count rows, not tables.**
  And `psql -tAc "show data_directory"` tells you where Postgres is really
  writing, which is the question a `docker inspect` of the mounts cannot answer
  on its own.

- **Before deploying a project that hasn't deployed in weeks, diff what will
  actually change on the target.** Every incident here came from the same
  shape: a change made weeks earlier, latent because nothing redeployed, and
  detonated by the first deploy that came along. The push is the trigger, not
  the cause — but the person pushing owns checking.

- **`pgdata/` is `drwx------` owned by uid 1000, so your shell user cannot
  read it.** Don't reach for `sudo` — do the work in a throwaway container,
  which runs as root and preserves ownership and permissions:

  ```sh
  docker run --rm -v /volume1/docker/bibliohack:/x alpine \
    sh -c "cp -a /x/pgdata /x/pgdata.copia-$(date +%Y%m%d%H%M%S)"
  ```

  Same trick for inspecting it (`ls`, `du`, reading `PG_VERSION`).

- **No hardcoded IPs, ever.** Postgres and MinIO bind to the NAS LAN IP so the
  off-NAS worker/embedder can reach them without exposing anything to the
  internet. That IP comes from `NAS_BIND_IP` in the NAS's `.env` — never
  written into the compose file.

  This cost an outage on 2026-08-26. The IP had been pinned to
  `192.168.1.130`; DHCP moved the NAS to `.131` at some point after the last
  deploy (2026-07-16), and the next deploy died starting Postgres with
  `bind: cannot assign requested address`. Six weeks of armed bomb that only
  goes off when someone deploys. `bibliohack-minio` survived only because it
  had held the old socket for seven weeks — a restart would have killed it too.

- **`Created` is not `Exited`.** If `docker ps -a` shows containers in
  `Created`, the deploy built and created them and then died *before starting
  them*. Look at the deploy job's log, not at the container logs — a container
  that never started has none.

- **A green CI is not a green deploy.** `deploy` is a separate job. Tests,
  lint, typecheck, docs and the docker build smoke can all pass while the
  deploy fails. Check the deploy job explicitly:
  `gh run view <id> -R jarcos/biblioHack --log-failed`.

- **A migration that drops or renames a column needs a crawler rebuild in the
  same session.** CD deploys the api, the frontend and the migration; it never
  rebuilds `bibliohack-crawler`. On 2026-09-30 migration `0024` dropped
  `relevance_score` from `bibliographic_records`. The crawler image was from
  09-28, so every job that writes records failed with `UndefinedColumnError`
  for 57 days: no ingest (72,816 tasks failed with «persist error:
  ProgrammingError»), no availability snapshots, no relevance recompute, no
  embeddings. Discovery kept working, so cursors moved and nothing looked
  stopped. After any migration that removes or renames something, rebuild
  the crawler (`docker compose -f docker-compose.crawler.yml up -d --build`,
  no `-p`) and check `docker logs bibliohack-crawler` for `UndefinedColumn`.
  `catalog requeue-failed --error-prefix "persist error"` recovers the tasks
  that failed in the meantime. Since 2026-11-26 this is enforced: every
  crawler job runs `bibliohack ops check-schema` first and refuses (exit 3)
  when the database isn't on `EXPECTED_SCHEMA_REVISION`
  (`shared/infrastructure/schema_revision.py`, a test keeps it on the Alembic
  head), and the `BiblioEsquemaDesincronizado` alert mails the rebuild
  command. So with a migration: bump the constant in the same commit, and
  rebuild the crawler right after the deploy. Never add `--remove-orphans`
  to that rebuild: `docker-compose.crawler.yml` shares the project with the
  main stack, so compose lists every other container (api, db, frontend…) as
  an "orphan" in its warning. With the flag, it would delete them all.

- **Hibernation: a push must not wake a paused system.** While the NAS holds
  `/volume1/docker/bibliohack/.hibernating`, deploys layer
  `docker-compose.hibernate.yml` (via `infra/deploy/compose.sh`). Never run
  `docker compose -f docker-compose.prod.yml up` by hand in that state; use
  `make wake`. Procedure and decisions: `docs/ops/hibernation-runbook.md`.
  Every service in the compose files needs a `mem_limit` (a test enforces it);
  CPU limits use `cpuset`, never `cpus:` (4.4 kernel, no CFS).

- **Index DDL on a table the crawler writes runs CONCURRENTLY, in an
  autocommit block.** On 2026-12-12 migration `0025` (CREATE INDEX, then DROP
  INDEX, in Alembic's single transaction) died on deploy with `deadlock
  detected`: the CREATE held a ShareLock on `bibliographic_records`, the DROP
  wanted AccessExclusiveLock, and a crawler transaction that had read the table
  was waiting to write. The transaction rolled back cleanly (schema still on
  `0024`), but the API had already been restarted on the new code: harmless
  only because that code didn't need the new schema. The embedding backfill
  writes that table all day, so a plain CREATE/DROP INDEX there is a deadlock
  waiting for a deploy. Use `op.get_context().autocommit_block()` with
  `CREATE/DROP INDEX CONCURRENTLY`, and rebuild an index an interrupted build
  left INVALID. But first check `pg_stat_progress_create_index`: an index is
  also INVALID while a session whose client died is still building it, and
  dropping it under that build fails (`0025` shows how; `test_migration_0025_live_writers.py`
  reproduces the interleaving). The fixed `0025` then outran the deploy job's
  25-minute budget and the job was cancelled mid-build, which is why such a
  revision is marked `ONLINE = True` and left to the detached online phase
  (`docker logs -f bibliohack-migrate-online`).

- **Never derive a copy's latest status from `availability_snapshots` in a
  request.** It is an 11.8M-row hypertable; `DISTINCT ON` over it, or a probe
  per copy across the catalogue, costs from seconds to minutes. Read
  `copy_latest_status` (one row per copy, kept by a trigger since `0026`),
  and for counts over many copies use the cached scoped cubes
  (`CachedScopedFacetCubes`). API sessions carry `statement_timeout`
  (`API_STATEMENT_TIMEOUT_SECONDS`, 30 s) and a cancelled statement answers
  503. A query that legitimately runs longer (a cube refresh) raises its own
  cap with `SET LOCAL statement_timeout` inside its transaction. Crawler
  sessions have no cap.

- **A KNN measures distance with `cosine_distance_to` (`catalog/infrastructure/postgres/knn_sql.py`).**
  Since 0028/0029 the only HNSW index is on `embedding::halfvec(1024)`.
  Postgres walks an expression index only when the ORDER BY uses that same
  expression, so a new query that writes `embedding.cosine_distance(...)`
  scans and sorts the whole embedded catalogue. The ORDER BY must still be
  the distance and nothing else (tie-breaks go in an outer query). The plan
  tests in `tests/catalog/test_catalog_http.py` check that the index is used.

- **Postgres memory is set on the command line, not in `postgresql.conf`.**
  `docker-compose.prod.yml` passes `shared_buffers=6GB`, `pg_prewarm` in
  `shared_preload_libraries` and `pg_prewarm.autoprewarm=on` with `-c`, which
  beats the `postgresql.conf` that lives in the data volume. When you add a
  preloaded library, keep `timescaledb` first in that list: without it the
  hypertables don't open. The hot set must live in shared_buffers, not in the
  OS cache: the half-precision HNSW index (2.2 GB), the catalogue heap (1.2 GB, which
  the KNN reads per candidate to apply the scope filter) and `copy_latest_status`
  (1 GB), which every result page probes once per copy. Together 4.5 GB: at
  4 GB of shared_buffers they evicted each other (2026-12-18, KNN 0.8-1.8 s). The OS cache doesn't
  hold them: a backfill (2026-12-12) or an SMB copy to the NAS (2026-12-13)
  evicts them within minutes, and new semantic searches then take 5-50 s.
  `migrate.sh` runs `bibliohack ops prewarm` after the migrations to load
  them with `pg_prewarm(rel, 'buffer')` (`HOT_INDEXES` in
  `prewarm_hot_indexes.py`, plus the heap when `PREWARM_CATALOGUE_HEAP` is on). When the hot set grows (the index does with the
  embedding backfill), grow shared_buffers with it. Run the prewarm by hand
  after a heavy job: `docker exec bibliohack-api bibliohack ops prewarm`.

- **Alert rules live in this repo, Prometheus lives on the NAS.**
  `infra/monitoring/prometheus/bibliohack-alerts.yml` is deployed by hand (the
  monitoring stack is not CD): `make monitoring-check`, copy it into
  `/volume1/docker/monitoring/grafana-stack/prometheus/rules/`, and POST
  `/-/reload` inside the `prometheus` container. A rule that only reaches the
  NAS untested is an alert that never fires.

- **`/healthz` is liveness, not «the site works».** It never touches the
  database. From 2026-12-19 to 12-30 it said `ok` with Postgres down while
  hibernation silenced every `Biblio*` alert. What tells us the site is down is
  the catalogue watch (`.github/workflows/catalogue-watch.yml`, script and
  thresholds in `infra/monitoring/uptime/`): it probes the public site from
  GitHub, counts rows and opens a `catalogue-down` issue. If you change the
  shape of `/catalog/browse` or `/catalog/search`, change the probe with it.

- **Hosted inference can stop being free under you.** In autumn 2026 Hugging
  Face stopped giving free accounts Inference credits; every embedding call
  (backfill and search-time query) answered `402 Payment Required` and the
  embed job just logged «batch failed». Embeddings now go through OpenRouter
  (`EMBEDDING_PROVIDER=openrouter`, same BGE-M3 model, about $0.01 per million
  tokens). Switching provider: run `catalog embed-check` first; it compares
  new vectors with stored ones and fails below cosine 0.99.

## Conventions

- **Ship workflow:** commit + push to `main`; CI gates everything and then
  auto-deploys to the NAS. Never deploy on a red pipeline.
- **Backend gate before pushing** (all also enforced in CI): `ruff format
  --check .`, `ruff check .`, `mypy src`, `pytest`.
- **Docs gate:** after editing any `.md`, run `make docs`; CI fails if
  `docs/site/` is out of date.
- **Migrations** ship in the api image and run on deploy
  (`infra/deploy/migrate.sh`); add an Alembic revision for every schema change.
  Regular migrations run inside the deploy job (`bibliohack ops migrate --phase
  blocking`). A revision that only builds or drops indexes CONCURRENTLY sets
  `ONLINE = True` and runs in the detached `bibliohack-migrate-online` container
  (`--phase online`), which outlives the job's 25 minutes. Don't mark anything
  else online: code that needs it would start without it.
- **Be a good OPAC citizen:** the crawler is polite by design (per-second
  throttle + per-run caps). Don't raise request rates casually — it hits a
  public library system.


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
