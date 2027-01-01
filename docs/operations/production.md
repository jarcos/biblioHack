---
title: "biblioHack — Production runbook"
h1: "Production runbook"
tagline: "Is it working, what watches it, and what to do when it isn't"
---
Anything on the NAS, even a read, needs José's explicit go-ahead. The database user
owns the database, so nothing prevents an accidental write: only `SELECT`.

## Is it working?

```sh
curl -s https://biblio.josearcos.me/healthz                      # the API process is alive
curl -s 'https://biblio.josearcos.me/catalog/browse?limit=1'     # the database answers, with ~1.7 M records
curl -s https://biblio.josearcos.me/api/status                   # frozen? semantic search on?
```

`/healthz` never touches the database. **Count rows, not tables**: an empty database
also has all its tables and answers 200.

On the NAS:

```sh
docker ps -a --filter name=bibliohack
docker logs --tail 100 bibliohack-crawler
docker exec -i bibliohack-postgres psql -U bibliohack -d bibliohack -P pager=off
```

```sql
select count(*) from bibliographic_records;
select status, count(*) from scrape_tasks group by 1;
select max(observed_at) from availability_snapshots where observed_at > now() - interval '3 days';
select left(last_error, 40), count(*) from scrape_tasks where status = 'failed' group by 1 order by 2 desc;
select pid, now() - query_start, left(query, 80) from pg_stat_activity where state <> 'idle';
show data_directory;
```

## What watches it

| Watcher | Checks | Tells |
| --- | --- | --- |
| UptimeRobot | Every 5 minutes: the catalogue returns records; and `/healthz` | Email |
| `catalogue-watch.yml` (GitHub) | Home, catalogue (at least a million records) and a search | Opens an issue and fails the run, which GitHub emails |
| Prometheus | The crawler's metrics, every 10 minutes | Email, through Alertmanager |
| Grafana | Latency: 5 % of requests above 5 s for 15 minutes | Email |

The first two work from outside, also during hibernation. GitHub is only a backup: it
skips many scheduled runs. If only the catalogue monitor fails, look at Postgres; if
both do, at the NAS or the tunnel.

To rehearse the GitHub watch (it opens a public issue, closed by the next good check):

```sh
gh workflow run catalogue-watch.yml -f base_url=https://biblio.josearcos.me/drill
```

### Alerts

| Alert | Means | Do |
| --- | --- | --- |
| `BiblioEsquemaDesincronizado` | The crawler's image and the database don't match | [Rebuild the crawler](deployment.md#the-crawler-is-rebuilt-by-hand) |
| `BiblioDisponibilidadSinActualizar` | No availability data for 26 h | Read the crawler's log |
| `BiblioRelevanciaCaducada` | Relevance is over 30 h old | Look at the `relevance` job |
| `BiblioFallosDeRastreo` | Over 200 failures in an hour | Group the errors; is the OPAC down or changed? |
| `BiblioDescubrimientoAtascado` | Discovery doesn't advance with results ahead | The OPAC may have changed its pages |
| `BiblioVectoresParados` | No new embeddings in 28 h | `catalog embed-check`; credit at the provider |
| `BiblioMetricasDeSaludObsoletas`, `…Ausentes` | The crawler isn't writing metrics | Is the container running? |

The rules are in `infra/monitoring/prometheus/`. To install a change:

```sh
make monitoring-check
cat infra/monitoring/prometheus/bibliohack-alerts.yml | ssh nas-deploy \
  'cat > /volume1/docker/monitoring/grafana-stack/prometheus/rules/bibliohack-alerts.yml'
ssh nas-deploy '/usr/local/bin/docker exec prometheus wget -qO- --post-data= http://localhost:9090/-/reload'
```

The windows for availability and embeddings depend on the crontab; a test checks that
they fit. The crawl dashboard is `infra/grafana/bibliohack-crawl-dashboard.json` and is
also copied by hand.

### Traces

The API sends traces with OpenTelemetry (FastAPI, asyncpg and Redis) to the shared
collector, and from there to Tempo and SigNoz. It only does so when the `OTEL_*`
variables are set, in production. The crawler and the import worker are not traced.

## When something is down

**The catalogue fails.**

1. `/healthz` doesn't answer: the NAS, the tunnel or the API. It answers: Postgres.
2. `docker ps -a`. `Created` means the container **never started**: compare the NAS's
   address with `NAS_BIND_IP` and read the log of the deploy job.
3. Start it with the script that respects hibernation:

   ```sh
   cd /volume1/docker/bibliohack && . infra/deploy/compose.sh && $DC up -d --no-build
   ```

4. Expect 503 errors for about five minutes while the caches fill. Count the rows.

**Search is slow.** Look at `Server-Timing`. If `db` dominates, the hot data has left
the memory (a restart, a heavy job): `docker exec bibliohack-api bibliohack ops prewarm`.
If `embed` or `rewrite` do, it is the provider.

**The crawler fails.**

- The log says `REFUSED`: the schema changed; rebuild it.
- Tasks failed for a known cause, already fixed. Look at the options first, and try it
  without writing:

  ```sh
  docker exec bibliohack-crawler bibliohack catalog requeue-failed --help
  ```

- A stopped job's query ends within seconds. If `pg_stat_activity` shows an old one, the
  crawler's image predates that check: rebuild it.
- Too many requests are never the answer: `CRAWL_RATE` stays at 1.

**No one gets email.** Accounts and alerts share the same Mailgun account (EU). After a
bounce, Mailgun blocks that address until it is removed from its list.

## Backups

`pg_dump` copies go to `/volume1/docker/db-backup`; hibernating always makes one first.
Restoring was rehearsed on 2026-08-28: it needs `shm_size: 2gb`, or the vector index
fails to build **without stopping the load**. After restoring, count the indexes too.
