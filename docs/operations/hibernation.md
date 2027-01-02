---
title: "biblioHack — Hibernation"
h1: "Hibernation"
tagline: "Pausing the system with the web still readable, and waking it up"
---

While the project is paused, the NAS should spend as little as possible and the web
should still serve the catalogue (browse, keyword search, record pages).

```sh
make hibernate ARGS=--dry-run     # print the plan, change nothing
make hibernate                    # slow down (ARGS="--since 2026-12-20" sets the date)
make wake ARGS=--dry-run
make wake
```

Both can be repeated safely. They run **on the NAS over SSH**
(`infra/deploy/hibernate.sh`, `wake.sh`), so they exist there only after a deploy.
Running either one is José's decision, every time.

## 1. What changes

| Service | While frozen | Memory limit (awake → frozen) |
| --- | --- | --- |
| `bibliohack-postgres` | kept, smaller (`shared_buffers` 6 GB → 1 GB) | 10 GB → 2 GB |
| `bibliohack-api` | kept, traces off | 2 GB → 768 MB |
| `bibliohack-frontend` | kept | 512 MB → 256 MB |
| `bibliohack-redis` | kept (sessions) | 128 MB → 96 MB |
| `bibliohack-crawler` | stopped | 4 GB → none |
| `bibliohack-import-worker` | stopped | 512 MB → none |
| `bibliohack-minio` | stopped | 1 GB → none |
| Prometheus, Grafana, Alertmanager | shared with other projects: left running, `Biblio*` alerts silenced | no change |

Measured on 2026-12-18: CPU of our containers −95 %, memory −74 % (6.6 → 1.7 GB).
Reads get slower: browse about 1 s and keyword search about 2 s. José accepted that;
2 GB of `shared_buffers` would win some of it back, in `docker-compose.hibernate.yml`.

The outside watchers ([Production runbook](production.md#what-watches-it)) are never
silenced: with the alerts off, they are the only ones that would notice an outage.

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
  Every service has a `mem_limit` in both (a test enforces it), and CPU limits use
  `cpuset`, never `cpus`.

## 3. Slow down (`make hibernate`)

Order, as the script runs it (each is a `STEP n:` line):

1. **measure** — `docker stats`, `free -m`, `uptime` into `.hibernation/`.
2. **backup** — `pg_dump -Fc` to `/volume1/docker/db-backup/`, then
   `pg_restore --list` must list entries or the script aborts. (`--skip-backup`
   exists; don't use it for the first hibernation.) The nightly copies are separate and
   the script doesn't pause them: see [Backups](production.md#pausing-and-resuming).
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
   (*rows, not tables*: see the [incident of 2026-08-26](incidents.md)), reads
   `/api/status`, takes the "after" measurement.

**The `.hibernating` marker is what protects you from CI.** `infra/deploy/compose.sh`
is sourced by CI's deploy and by `migrate.sh`; while the marker exists they use
the overlay, so a green push to `main` redeploys the *frozen* stack instead of
waking it. Only `wake.sh` removes it.

Acceptance after slow down (by hand, from outside):

```sh
curl -s https://biblio.josearcos.me/api/status
curl -s -o /dev/null -w '%{time_total}\n' 'https://biblio.josearcos.me/catalog/browse'
curl -s -o /dev/null -w '%{time_total}\n' 'https://biblio.josearcos.me/catalog/search?q=quijote'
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
   `docker compose -f docker-compose.crawler.yml up -d` (with `--build` if the schema
   changed meanwhile). Supercronic staggers the jobs
   on its own crontab, and `CRAWL_RATE` / `DISCOVER_MAX` / `WORKER_MAX` live in
   that compose file, **unchanged**: do not raise the OPAC request rate on the
   way back. Never add `--remove-orphans`.
6. **unsilence** — expires the `Biblio*` silence.
7. **verify** — schema OK again, `/api/status` shows `frozen_since: null`, "awake" measurement.

Acceptance after wake up, by hand:

- `docker logs bibliohack-crawler` shows jobs running at the previous pace; no `schema drift` refusals.
- Browse < 1 s and «solo disponibles» ~0.3 s (warm); semantic search back in its
  previous range. On 2026-12-31 new queries took 7.5–9.5 s after waking, against a
  median of 1.2 s before; see [Status](../project/status.md).
- Prometheus: the `Biblio*` alerts are green (the health job writes its textfile every 10 min,
  so allow ~15 min before judging `BiblioMetricasDeSaludObsoletas`).
- The «datos congelados» banner is gone.
- The Grafana crawl dashboard shows new activity.
- **The nightly copies are on**: `PROYECTOS_HIBERNADOS` is empty in
  `/volume1/docker/db-backup/.env` and, the next morning, `dumps/cron.log` says
  `bibliohack  OK`. `make wake` doesn't do it:
  [Backups](production.md#pausing-and-resuming).

## 5. Traps

- Run `hibernate.sh` only after a deploy that contains it, and after any change to
  the overlay, **dry-run first**.
- Don't `docker compose … up` by hand during hibernation without
  `-f docker-compose.hibernate.yml`: that is a wake of the stack without the
  crawler bookkeeping. Source `infra/deploy/compose.sh` and use `$DC`.
- Before the first deploy after weeks of hibernation, compare what will change on the
  NAS ([Deployment](deployment.md#traps-of-this-nas)).
- **`make wake` only lifts the Alertmanager silence.** If someone also switched off the
  rules or the `postgres-biblio` exporter by hand, switch them on again (it happened on
  2026-12-28).
- The ceilings in `docker-compose.prod.yml` (`mem_limit`) were set generously on
  purpose, before any measurement. Tighten them from the baseline, not by guess.
