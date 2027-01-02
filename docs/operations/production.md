---
title: "biblioHack — Production runbook"
h1: "Production runbook"
tagline: "Is it working, what watches it, and what to do when it isn't"
---
Anything on the NAS, even a read, needs José's explicit go-ahead. `psql` there
connects as the owner of the database, so nothing prevents an accidental write: only
`SELECT`.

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
the memory (a restart, a heavy job). In `/volume1/docker/bibliohack`, load it again:
`. infra/deploy/compose.sh && $ADMIN bibliohack ops prewarm`. If `embed` or `rewrite` do,
it is the provider.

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

The `db-backup` container copies every database on the NAS. It is shared with other
projects, so its code is not in this repository: it lives in
`/volume1/docker/db-backup`, and its log is `dumps/cron.log` there.

| Copy | When | Kept |
| --- | --- | --- |
| On the NAS, `dumps/bibliohack/` | Every night at 03:30, about 30 minutes | 14 days, never fewer than 3 |
| Cloudflare R2, encrypted | Once a week, after the nightly dump | 1 |
| On the NAS, `bibliohack-hibernate-*.dump` | Each time the system hibernates | Until deleted by hand |

- The upload to R2 is downloaded and compared in full before the previous copy is deleted.
- R2 has no spending cap: above a monthly average of 10 GB it charges. The script refuses
  to upload a dump over 8.5 GB. On 2027-01-01 it was 6.3 GB, about 70 % of it embeddings.
- **The copies in R2 can't be opened without `rclone.conf`**, which holds the encryption
  password. José keeps a copy outside the NAS. If the file changes, that copy must too.
- `CopiaObsoleta` fires after 36 hours without a dump and `CopiaExternaObsoleta` after 8.5
  days without an upload. Both read `textfile/backup_*.prom`: **without those files there
  is no alert**.

### Pausing and resuming

`PROYECTOS_HIBERNADOS` in `/volume1/docker/db-backup/.env` lists the projects that are not
copied. `make hibernate` and `make wake` don't touch it. To resume:

1. Leave it empty: `PROYECTOS_HIBERNADOS=`
2. Move the files of biblioHack in `textfile/hibernado/` back to `textfile/`.
3. Recreate the container, or it keeps the old value:
   `cd /volume1/docker/db-backup && docker compose up -d`
4. The next morning, `cron.log` must say `bibliohack  OK`.

A copy on demand, of every project: `docker exec db-backup /usr/local/bin/backup.sh`.

### Restoring

Rehearsed from R2 on 2027-01-02, in a temporary container: 24 minutes for the data and
1 h 53 min for the vector index. Production was not touched. Always restore into an empty
database, never over the live one.

1. Start an empty Postgres from the production image, without network. The NAS's kernel
   rejects `--cpus`.

   ```sh
   docker run -d --name bibliohack-restore --network none \
     --cpuset-cpus 2,3 --memory 5g --shm-size 3g \
     -e POSTGRES_USER=bibliohack -e POSTGRES_DB=empty -e POSTGRES_HOST_AUTH_METHOD=trust \
     "$(docker inspect bibliohack-postgres --format '{{.Image}}')" \
     postgres -c shared_buffers=1GB -c shared_preload_libraries=timescaledb
   ```

2. Prepare the database. TimescaleDB has to know that a restore is coming.

   ```sh
   PSQL="docker exec -i bibliohack-restore psql -h 127.0.0.1 -U bibliohack"
   $PSQL -d empty -c 'create database bibliohack template template0'
   $PSQL -d bibliohack -c 'create extension timescaledb' -c 'select timescaledb_pre_restore()'
   ```

3. Load the dump, leaving the vector index for later. For a copy on the NAS, replace the
   `rclone` command with `cat /dumps/bibliohack/<file>`.

   ```sh
   docker exec db-backup rclone --config /rclone/rclone.conf lsf r2crypt:bibliohack
   docker exec db-backup rclone --config /rclone/rclone.conf cat r2crypt:bibliohack/<file> \
     | gunzip | LC_ALL=C grep -a -v '^CREATE INDEX ix_bibrec_embedding_hnsw_half ' \
     | $PSQL -d bibliohack -q -o /dev/null
   $PSQL -d bibliohack -c 'select timescaledb_post_restore()' -c 'analyze'
   ```

   One error is expected: `unrecognized configuration parameter "transaction_timeout"`. The
   dump comes from a newer `pg_dump` than the server.

4. Build the vector index. It needs shared memory, or it fails **without stopping
   anything**; that is why the container has `--shm-size 3g`.

   ```sql
   SET maintenance_work_mem = '2800MB';
   CREATE INDEX ix_bibrec_embedding_hnsw_half ON bibliographic_records
     USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops);
   ```

5. Count the rows, not the tables, and the indexes too; none may be invalid
   (`select count(*) from pg_index where not indisvalid`).
6. Before the API uses a restored database, create its role again:
   [`ops grant-api-access`](deployment.md#the-apis-database-role). Roles are not in the dump.
7. After a rehearsal, delete the container: `docker rm -f -v bibliohack-restore`.
