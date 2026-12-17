#!/bin/sh
# SLOW DOWN: put biblioHack into hibernation. Runs on the NAS, from the project
# directory (`make hibernate` pipes it over ssh). Idempotent: run it again and
# it converges instead of failing. Runbook: docs/ops/hibernation-runbook.md.
#
#   sh hibernate.sh --dry-run                 # print the plan, change nothing
#   sh hibernate.sh [--since YYYY-MM-DD] [--skip-backup] [--drain-timeout SECS]
#
# Order matters: back up first, stop the crawler CLEANLY (let the batch in
# flight finish — a killed job is how migration 0025 got an orphan index
# build), check Postgres is clean, silence the crawler alerts, park what
# nothing reads, and only then shrink the stack.
set -eu

DRY=0
SINCE="$(date -u +%Y-%m-%d)"
SKIP_BACKUP=0
DRAIN_TIMEOUT=7200 # WORKER_TIMEOUT 6000 s + discover 900 s + margin
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --since) SINCE="${2:?--since needs a date}"; shift ;;
    --skip-backup) SKIP_BACKUP=1 ;;
    --drain-timeout) DRAIN_TIMEOUT="${2:?--drain-timeout needs seconds}"; shift ;;
    *) echo "unknown argument: $1" >&2; exit 64 ;;
  esac
  shift
done
case "$SINCE" in
  [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;;
  *) echo "--since must be YYYY-MM-DD, got: $SINCE" >&2; exit 64 ;;
esac

cd "${PROJECT_DIR:-.}"
. "$(dirname "$0")/compose.sh"
PG="${POSTGRES_CONTAINER:-bibliohack-postgres}"
PGUSER="${POSTGRES_USER:-bibliohack}"
PGDB="${POSTGRES_DB:-bibliohack}"
CRAWLER="${CRAWLER_CONTAINER:-bibliohack-crawler}"
ALERTMANAGER="${ALERTMANAGER_CONTAINER:-alertmanager}"
BACKUP_DIR="${BACKUP_DIR:-/volume1/docker/db-backup}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR=".hibernation"
SILENCE_COMMENT="bibliohack-hibernation"

say() { printf '%s\n' "$*"; }
step() { say ""; say "STEP $1: $2"; }
# run: print the command in dry-run, execute it otherwise.
run() {
  if [ "$DRY" -eq 1 ]; then say "+ $*"; else "$@"; fi
}
psql_q() { $DOCKER exec "$PG" psql -U "$PGUSER" -d "$PGDB" -tAc "$1"; }
running() { [ "$($DOCKER inspect -f '{{.State.Running}}' "$1" 2>/dev/null || echo false)" = "true" ]; }

[ "$DRY" -eq 1 ] && say "dry-run: nothing below is executed; '+' lines are the commands that would run"
say "hibernating since $SINCE (project dir: $(pwd))"

# ── 1. measure (before) ───────────────────────────────────────────
step 1 "measure — baseline CPU/RAM into $OUT_DIR/before-$STAMP.txt"
if [ "$DRY" -eq 1 ]; then
  say "+ $DOCKER stats --no-stream; free -m; uptime  > $OUT_DIR/before-$STAMP.txt"
else
  mkdir -p "$OUT_DIR"
  { $DOCKER stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'; free -m; uptime; } | tee "$OUT_DIR/before-$STAMP.txt"
fi

# ── 2. backup ─────────────────────────────────────────────────────
step 2 "backup — verified pg_dump before touching anything"
if [ "$SKIP_BACKUP" -eq 1 ]; then
  say "skipped (--skip-backup)"
elif [ "$DRY" -eq 1 ]; then
  say "+ $DOCKER exec $PG pg_dump -U $PGUSER -Fc $PGDB > $BACKUP_DIR/bibliohack-hibernate-$STAMP.dump"
  say "+ $DOCKER exec -i $PG pg_restore --list < dump   (must list > 0 entries, else abort)"
else
  dump="$BACKUP_DIR/bibliohack-hibernate-$STAMP.dump"
  $DOCKER exec "$PG" pg_dump -U "$PGUSER" -Fc "$PGDB" >"$dump"
  entries="$($DOCKER exec -i "$PG" pg_restore --list <"$dump" | wc -l)"
  if [ "$entries" -lt 1 ]; then echo "backup $dump lists no entries — aborting" >&2; exit 2; fi
  say "backup ok: $dump ($entries TOC entries, $(du -h "$dump" | cut -f1))"
fi

# ── 3. crawler ────────────────────────────────────────────────────
step 3 "crawler — stop scheduling, drain the batch in flight, no restart"
if [ "$DRY" -eq 1 ]; then
  say "+ $DOCKER update --restart=no $CRAWLER"
  say "+ $DOCKER kill --signal=TERM $CRAWLER   # supercronic (PID 1): no new jobs, waits for the running one"
  say "+ wait until $CRAWLER exits on its own (up to ${DRAIN_TIMEOUT}s); never SIGKILL a running job"
elif running "$CRAWLER"; then
  $DOCKER update --restart=no "$CRAWLER" >/dev/null
  $DOCKER kill --signal=TERM "$CRAWLER" >/dev/null
  waited=0
  while running "$CRAWLER"; do
    if [ "$waited" -ge "$DRAIN_TIMEOUT" ]; then
      echo "crawler still draining after ${DRAIN_TIMEOUT}s. It will not be killed: its scheduler is" >&2
      echo "already stopped, so wait (docker logs -f $CRAWLER) and re-run this script." >&2
      exit 1
    fi
    sleep 15
    waited=$((waited + 15))
  done
  say "crawler stopped after ${waited}s of draining"
else
  $DOCKER update --restart=no "$CRAWLER" >/dev/null 2>&1 || true
  say "crawler already stopped"
fi

# ── 4. postgres clean ─────────────────────────────────────────────
step 4 "postgres-clean — no zombie queries, no invalid indexes (lesson of migration 0025)"
if [ "$DRY" -eq 1 ]; then
  say "+ psql: select count(*) from pg_stat_activity where state <> 'idle' and pid <> pg_backend_pid() and query_start < now() - interval '5 min'   (must be 0)"
  say "+ psql: select count(*) from pg_index where not indisvalid   (must be 0)"
else
  zombies="$(psql_q "select count(*) from pg_stat_activity where datname = '$PGDB' and state <> 'idle' and pid <> pg_backend_pid() and query_start < now() - interval '5 min'")"
  invalid="$(psql_q "select count(*) from pg_index where not indisvalid")"
  say "long-running queries: $zombies · invalid indexes: $invalid"
  if [ "$zombies" != "0" ] || [ "$invalid" != "0" ]; then
    echo "postgres is not clean — inspect pg_stat_activity / pg_index before hibernating" >&2
    exit 2
  fi
fi

# ── 5. silence ────────────────────────────────────────────────────
step 5 "silence — Biblio* alerts muted so a paused crawler raises no false alarms"
AM="$DOCKER exec $ALERTMANAGER amtool --alertmanager.url=http://localhost:9093"
if [ "$DRY" -eq 1 ]; then
  say "+ $AM silence add 'alertname=~Biblio.*' --comment=$SILENCE_COMMENT --duration=8760h   (skipped if one is already active)"
elif running "$ALERTMANAGER"; then
  if [ -n "$($AM silence query -q 'alertname=~Biblio.*')" ]; then
    say "a Biblio* silence is already active"
  else
    $AM silence add 'alertname=~Biblio.*' --comment="$SILENCE_COMMENT" --author=hibernate.sh --duration=8760h
  fi
else
  say "no '$ALERTMANAGER' container here: silence 'alertname=~Biblio.*' by hand (runbook, §3)"
fi

# ── 6. park ───────────────────────────────────────────────────────
step 6 "park — import-worker and minio (nothing reads them while paused)"
for c in bibliohack-import-worker bibliohack-minio; do
  run $DOCKER update --restart=no "$c"
  run $DOCKER stop "$c"
done

# ── 7. apply ──────────────────────────────────────────────────────
step 7 "apply — marker + overlay: smaller Postgres, frozen API, no paid calls"
if [ "$DRY" -eq 1 ]; then
  say "+ echo $SINCE > .hibernating"
else
  echo "$SINCE" >.hibernating
fi
FROZEN_SINCE="$SINCE"
export FROZEN_SINCE
case "$DC" in *docker-compose.hibernate.yml*) ;; *) DC="$DC -f docker-compose.hibernate.yml" ;; esac
# Recreates postgres (1-2 min of downtime while it flushes buffers) and the api.
run $DC up -d --no-build --no-deps postgres redis api frontend

# ── 8. verify ─────────────────────────────────────────────────────
step 8 "verify — rows, not tables; the API answers and says frozen; measure again"
if [ "$DRY" -eq 1 ]; then
  say "+ wait for $PG healthy; psql: select count(*) from bibliographic_records  (must be > 0)"
  say "+ GET /api/status from inside the api container (frozen_since=$SINCE)"
  say "+ $DOCKER stats --no-stream; free -m  > $OUT_DIR/after-$STAMP.txt"
else
  tries=0
  until [ "$($DOCKER inspect -f '{{.State.Health.Status}}' "$PG")" = "healthy" ]; do
    tries=$((tries + 1)); [ "$tries" -le 60 ] || { echo "postgres not healthy after 5 min" >&2; exit 1; }
    sleep 5
  done
  rows="$(psql_q 'select count(*) from bibliographic_records')"
  say "bibliographic_records: $rows rows"
  [ "$rows" -gt 0 ] || { echo "no rows — wrong data directory?" >&2; exit 1; }
  sleep 20 # api start + facet-cube warm-up
  $DOCKER exec bibliohack-api python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/status').read().decode())"
  { $DOCKER stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'; free -m; uptime; } | tee "$OUT_DIR/after-$STAMP.txt"
fi
say ""
say "hibernating. Wake with: make wake"
