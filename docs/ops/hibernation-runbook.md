---
title: biblioHack — Hibernation runbook
h1: 📚 biblioHack
tagline: Slow down and wake up — the project paused, the web still readable
---

# Hibernation runbook: slow down & wake up

Goal: with the project paused, burn the least CPU and RAM on the NAS while the
web and the API keep serving the catalogue already loaded (browse, keyword
search, book page). Reactivating must be a documented, repeatable procedure.

Two commands do it, both idempotent, both with `--dry-run`:

```sh
make hibernate ARGS=--dry-run     # print the plan, change nothing
make hibernate                    # slow down  (ARGS="--since 2026-12-20" to fix the date)
make wake ARGS=--dry-run
make wake                         # wake up
```

They run **on the NAS over ssh** (`infra/deploy/hibernate.sh`, `wake.sh`), so
they only exist there after a deploy. In Claude Code's auto mode,
`ssh *nas*` and `docker compose -f docker-compose.prod.yml` are blocked
unless José asks for that exact action: running either command against
production is his call, every time.

## 1. Inventory (read-only) and classification

Take the baseline first — `hibernate.sh` does it as step 1 and saves it in
`.hibernation/before-<stamp>.txt` on the NAS; by hand:

```sh
ssh nas-deploy '/usr/local/bin/docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"; free -m; uptime'
ssh nas-deploy '/usr/local/bin/docker exec bibliohack-postgres psql -U bibliohack -tAc "show shared_buffers"'
ssh nas-deploy 'crontab -l; cat /volume1/docker/bibliohack/infra/crawler/crontab'   # host timers vs supercronic
```

| Service | Role | Class | While frozen | Memory ceiling (prod → frozen) |
|---|---|---|---|---|
| `bibliohack-postgres` | the catalogue | **essential** | kept, shrunk | 8 GB → 2 GB |
| `bibliohack-api` | read API | **essential** | kept, 1 uvicorn worker | 2 GB → 768 MB |
| `bibliohack-frontend` | static web (`serve`) | **essential** | kept | 512 MB → 256 MB |
| `bibliohack-redis` | sessions | **essential** (logins) | kept | 128 MB → 96 MB |
| `bibliohack-crawler` | supercronic: discover/worker, refresh, covers, embed, relevance, canon, shelf, backlist, health | **stoppable** | stopped, restart `no` | 6 GB → — |
| `bibliohack-import-worker` | Dramatiq shelf imports | pausable | stopped | 512 MB → — |
| `bibliohack-minio` | cover store (storage only; covers are served from the filesystem) | pausable | stopped | 1 GB → — |
| `bibliohack-migrate-online` | one-shot online migration | stoppable | already exited | — |
| Prometheus / Grafana / Alertmanager / node-exporter | **shared monitoring stack** (`/volume1/docker/monitoring/grafana-stack`, also used by other projects) | not ours to stop | **alerts silenced, stack left running** | — |
| deploy | GitHub Actions → ssh, no timer on the NAS | n/a | the `.hibernating` marker keeps it from waking the system | — |

Measured on 2026-12-18 (first real run; `docker stats` of the `bibliohack-*` containers):

| | Before | After (settled, ~5 min) | Δ |
|---|---|---|---|
| Aggregate CPU at idle (sum of CPU%) | 19.2 % (crawler 13.5, postgres 4.0, api 0.7, redis 0.7, import-worker 0.2) | 2.5 % (postgres 1.4, redis 0.7, api 0.4) | **−87 %** |
| RAM of the bibliohack containers | 6.56 GiB (postgres 5.63, crawler 0.60, api 0.11, minio 0.09, import 0.08) | 1.65 GiB (postgres 1.53, api 0.10, redis 0.01, frontend 0.02) | **−75 %** |
| Host `available` memory (`free -m`) | 6,543 MB | 10,328 MB | +3.8 GB |
| `pg_stat_activity` / invalid indexes | — | 0 active queries / 0 invalid | clean |
| Backup | — | 5.8 GB `pg_dump -Fc`, 403 TOC entries, verified | ok |
| Crawler drain | — | stopped cleanly after 135 s | ok |

Latency from outside right after slow down (cold `shared_buffers`, then warm):

| Request | First (cold) | Second (warm) |
|---|---|---|
| `/catalog/browse` | 2.8 s | 0.4 s |
| `/catalog/search?q=quijote` | 5.4 s | — |
| `/catalog/search?mode=semantic` | 0.6 s, `mode: "keyword"` (fallback works) | — |
| `/browse` (page) | 0.25 s | — |

Settled measurement, ~3.5 h later (2026-12-18): bibliohack containers 0.9 % CPU
(−95 %) and 1.71 GiB (−74 %); NAS load average 3.17/2.73/3.04 → 1.30/1.11/1.09
(−58 %); host `available` memory 6.5 → 10.6 GB. Warm latency with 1 GB of
`shared_buffers`: browse ≈ 1.0 s, keyword search 1.7–2.1 s (it was 0.1–0.25 s and
0.1–0.8 s awake), i.e. browse is **no longer under 1 s** while hibernated.

**Decision (José, 2026-12-18): keep `shared_buffers=1GB`.** The CPU saving does not
depend on it; 2 GB would give back some of the speed for little RAM, and stays
available as a one-line change in `docker-compose.hibernate.yml` if the slower
reads ever matter. Waking restores 4 GB.

Reading the numbers: the CPU target (> 80 %) is met; RAM is freed except
Postgres, which sits at 1.5 GiB of its 2 GiB ceiling — mostly page cache, but
watch for OOM restarts and raise the ceiling if they appear. Cold reads right
after the Postgres restart are the price of 1 GB of `shared_buffers`.

### Decisions

- **`shared_buffers` 6 GB → 1 GB** (also `work_mem` 4 MB, `max_connections` 30,
  no parallel query). *Latency on waking vs RAM freed.* The 6 GB exists for the
  semantic KNN (HNSW half-vector index 2.2 GB + catalogue heap 1.2 GB + copy state 1 GB); with semantic
  search off, browse (facet cubes live in the API process), keyword search and
  the book page fit comfortably in 1 GB. The price: the first reads after waking
  come from disk, which `wake.sh` pays *before* the crawler starts (prewarm).
  If the measured idle RAM is acceptable, keep 6 GB and skip the shrink — edit
  the overlay, the test still passes.
- **API workers:** already one (`infra/backend.Dockerfile` runs a single
  uvicorn). Nothing to reduce; the overlay only caps memory and CPU.
- **OpenTelemetry export off while frozen** (`OTEL_*_EXPORTER=none`): nobody is
  watching traces of a paused site. The `opentelemetry-instrument` CMD is
  untouched; waking restores export.
- **Monitoring:** the Prometheus stack is shared with other projects, so it is
  **not** stopped. The `Biblio*` alerts are silenced in Alertmanager instead.
  That leaves nothing on the NAS watching the site, so the *catalogue watch*
  (GitHub Actions, §6) does it from outside and is **never silenced**.
  If you decide to stop it anyway, that is a separate manual call.
- **CPU limits use `cpuset`, never `cpus:`** — the NAS's 4.4 kernel has no CFS
  quota (`NanoCPUs can not be set`). A test forbids `cpus:`.

## 2. What the code does while frozen

- `GET /api/status` → `{"frozen_since": "2026-12-20", "semantic_search": false}`.
  Settings `FROZEN_SINCE` and `SEMANTIC_SEARCH_ENABLED`, set only by the overlay.
- The web shows a banner «Datos congelados desde el …»: availability is no
  longer reliable once the crawler stops. It renders nothing when awake.
- `SEMANTIC_SEARCH_ENABLED=false` makes the embedder and the query rewriter
  absent, and the recommender writes no LLM rationales or cold-start
  classification: **no OpenRouter call of any kind**. `/catalog/search?mode=semantic`
  falls back to keyword and reports `mode: "keyword"`; browse, keyword search and
  book pages are untouched.
- `docker-compose.hibernate.yml` is an overlay over `docker-compose.prod.yml`.
  Every service has a `mem_limit` in both (a test enforces it).

## 3. Slow down (`make hibernate`)

Order, as the script runs it (each is a `STEP n:` line):

1. **measure** — `docker stats`, `free -m`, `uptime` into `.hibernation/`.
2. **backup** — `pg_dump -Fc` to `/volume1/docker/db-backup/`, then
   `pg_restore --list` must list entries or the script aborts. (`--skip-backup`
   exists; don't use it for the first hibernation.)
3. **crawler** — `docker update --restart=no`, then **SIGTERM** to the container.
   PID 1 is `supercronic`: it stops scheduling and waits for the job in flight
   (a worker run takes up to ~100 min: `WORKER_TIMEOUT` 6000 s), then exits. The
   script waits up to `--drain-timeout` (7200 s) and **never SIGKILLs**; on
   timeout it exits 1 and you re-run it later. A killed job is how migration
   `0025` ended up with an orphan index build. Check
   `docker logs bibliohack-crawler` shows supercronic shutting down.
4. **postgres-clean** — no query running > 5 min, and
   `select count(*) from pg_index where not indisvalid` = 0; otherwise it aborts
   (exit 2) before shrinking anything.
5. **silence** — `amtool silence add 'alertname=~Biblio.*'` (8760 h) in the
   `alertmanager` container; skipped if one exists. If your container has another
   name: `ALERTMANAGER_CONTAINER=… make hibernate`, or do it in the Alertmanager UI.
6. **park** — `import-worker` and `minio`: restart `no`, stopped.
7. **apply** — writes `.hibernating` (the date) and runs
   `docker compose -f docker-compose.prod.yml -f docker-compose.hibernate.yml up -d --no-build --no-deps postgres redis api frontend`.
   This **recreates Postgres**: 1–2 minutes of downtime while it flushes buffers
   (`stop_grace_period: 2m`).
8. **verify** — waits for Postgres, counts rows in `bibliographic_records`
   (*rows, not tables*: see the 2026-08-26 incident in `AGENTS.md`), reads
   `/api/status`, takes the "after" measurement.

**The `.hibernating` marker is what protects you from CI.** `infra/deploy/compose.sh`
is sourced by CI's deploy and by `migrate.sh`; while the marker exists they use
the overlay, so a green push to `main` redeploys the *frozen* stack instead of
waking it. Only `wake.sh` removes it.

Acceptance after slow down (by hand, from outside):

```sh
curl -s https://biblio.josearcos.me/api/status
curl -s -o /dev/null -w '%{time_total}\n' 'https://biblio.josearcos.me/api/catalog/browse'
curl -s -o /dev/null -w '%{time_total}\n' 'https://biblio.josearcos.me/api/catalog/search?q=quijote'
docker exec bibliohack-postgres psql -U bibliohack -tAc "select pid,state,now()-query_start,left(query,60) from pg_stat_activity where datname='bibliohack' and state<>'idle'"
docker exec bibliohack-postgres psql -U bibliohack -tAc "select count(*) from pg_index where not indisvalid"   # 0
```

## 4. Wake up (`make wake`)

1. **restore** — removes `.hibernating`; `docker compose -f docker-compose.prod.yml up -d --no-build …`
   brings Postgres back to 6 GB, the API unfrozen, minio and the import worker
   up. No rebuild: it uses the images already on the NAS.
2. **schema** — `bibliohack ops check-schema` must print `schema OK: database and image both at <rev>`.
   Exit 3 means drift: the script remembers it and rebuilds the crawler in step 5.
3. **migrate** — `infra/deploy/migrate.sh`: blocking phase inside, online phase
   in the detached `bibliohack-migrate-online` container (watch it with
   `docker logs -f`). Nothing pending → it returns at once.
4. **warm** — `bibliohack ops prewarm` reads the hot set back into the 6 GB, then
   waits `--warmup` (120 s) so the API's facet cubes are built. *Why before the
   crawler:* the cold start costs ~20 s for the first «solo disponibles» and ~12 s
   for the first two requests; the crawler's first jobs would pile on top.
5. **crawler** — `docker update --restart=unless-stopped` and
   `docker compose -f docker-compose.crawler.yml up -d` (`--build` only after a
   migration that dropped or renamed something). Supercronic staggers the jobs
   on its own crontab, and `CRAWL_RATE` / `DISCOVER_MAX` / `WORKER_MAX` live in
   that compose file, **unchanged**: do not raise the OPAC request rate on the
   way back. Never add `--remove-orphans`.
6. **unsilence** — expires the `Biblio*` silence.
7. **verify** — schema OK again, `/api/status` shows `frozen_since: null`, "awake" measurement.

Acceptance after wake up, by hand:

- `docker logs bibliohack-crawler` shows jobs running at the previous pace; no `schema drift` refusals.
- Browse < 1 s and «solo disponibles» ~0.3 s (warm); semantic search back in its
  previous range (new ≈ 1.6–4.4 s, repeated ≈ 0.8–1.2 s; `Server-Timing` header).
- Prometheus: the `Biblio*` alerts are green (the health job writes its textfile every 10 min,
  so allow ~15 min before judging `BiblioMetricasDeSaludObsoletas`).
- The «datos congelados» banner is gone.
- Crawler health from `bibliohack-catalog-health` / the Grafana crawl dashboard.

## 5. Traps

- Run `hibernate.sh` only after a deploy that contains it, and after any change to
  the overlay, **dry-run first**.
- Don't `docker compose … up` by hand during hibernation without
  `-f docker-compose.hibernate.yml`: that is a wake of the stack without the
  crawler bookkeeping. Source `infra/deploy/compose.sh` and use `$DC`.
- The first deploy after hibernating a project that sat for weeks: diff what will
  change on the NAS before pushing (`AGENTS.md`, *Deploy traps*).
- The ceilings in `docker-compose.prod.yml` (`mem_limit`) were set generously on
  purpose, before any measurement. Tighten them from the baseline, not by guess.

## 6. When the catalogue is down (the catalogue watch)

From 2026-12-19 to 12-30, hibernated, Postgres was down and nobody was told: the
NAS had changed address, `NAS_BIND_IP` still held the old one, and Postgres could
not bind. `/healthz` said `ok` throughout (it is a liveness probe and never
touches the database) and the `Biblio*` alerts were silenced.

`.github/workflows/catalogue-watch.yml` now asks every half hour, from outside,
for what a visitor asks for: the home page, `/catalog/browse` (at least 1,000,000
records: *rows, not status codes*) and a keyword search. A failure is retried for
six minutes, so a deploy, `make hibernate`, `make wake` or a cold start doesn't
raise it. Then:

- it opens an issue labelled `catalogue-down` assigned to the repo owner, which
  GitHub mails, and fails that run, which GitHub mails too;
- while the outage lasts it comments once a day and stays quiet otherwise;
- on recovery it closes the issue.

It needs no change on the NAS and works asleep or awake, or with the whole NAS
off. Limits: GitHub may delay or drop a scheduled run, so allow about an hour; and
GitHub disables schedules after 60 days without repository activity, which a
weekly job prevents by re-enabling the workflow. The issue is public, like the repo.

Rehearse it after changing it (sends a real notice; the next scheduled run closes it):

```sh
gh workflow run catalogue-watch.yml -f base_url=https://biblio.josearcos.me/drill
```

When it fires, in this order (NAS commands need José's OK):

1. `curl -s https://biblio.josearcos.me/healthz`. No answer: the NAS, the tunnel
   or the API. `ok`: suspect Postgres.
2. `docker ps -a` on the NAS. `bibliohack-postgres` in `Created` or restarting:
   compare the NAS's current LAN address with `NAS_BIND_IP` in its `.env`.
3. After fixing it, start the stack through `infra/deploy/compose.sh` (`$DC up -d
   --no-build`), so a hibernated system stays hibernated. Expect 503 for about
   five minutes while the caches fill.
