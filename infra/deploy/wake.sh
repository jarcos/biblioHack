#!/bin/sh
# WAKE UP: undo hibernate.sh and bring the crawler back at its previous pace.
# Runs on the NAS from the project directory (`make wake` pipes it over ssh).
# Idempotent. Runbook: docs/ops/hibernation-runbook.md.
#
#   sh wake.sh --dry-run
#   sh wake.sh [--warmup SECS]
#
# Order matters: the stack first (full Postgres memory back), then the schema
# guard and any pending migration, then a cache warm-up, and ONLY THEN the
# crawler — its first jobs must not compete with the cold start (first
# «solo disponibles» ~20 s, first two requests ~12 s). CRAWL_RATE is never
# touched: it lives in docker-compose.crawler.yml, unchanged.
set -eu

DRY=0
WARMUP=120
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --warmup) WARMUP="${2:?--warmup needs seconds}"; shift ;;
    *) echo "unknown argument: $1" >&2; exit 64 ;;
  esac
  shift
done

cd "${PROJECT_DIR:-.}"
. "$(dirname "$0")/compose.sh"
PG="${POSTGRES_CONTAINER:-bibliohack-postgres}"
PGUSER="${POSTGRES_USER:-bibliohack}"
PGDB="${POSTGRES_DB:-bibliohack}"
ALERTMANAGER="${ALERTMANAGER_CONTAINER:-alertmanager}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR=".hibernation"
DCP="$DOCKER compose -f docker-compose.prod.yml" # prod only: the overlay is gone

say() { printf '%s\n' "$*"; }
step() { say ""; say "STEP $1: $2"; }
run() {
  if [ "$DRY" -eq 1 ]; then say "+ $*"; else "$@"; fi
}
psql_q() { $DOCKER exec "$PG" psql -U "$PGUSER" -d "$PGDB" -tAc "$1"; }
running() { [ "$($DOCKER inspect -f '{{.State.Running}}' "$1" 2>/dev/null || echo false)" = "true" ]; }

[ "$DRY" -eq 1 ] && say "dry-run: nothing below is executed; '+' lines are the commands that would run"

# ── 1. restore ────────────────────────────────────────────────────
step 1 "restore — drop the overlay: Postgres back to 4 GB buffers, api unfrozen"
if [ "$DRY" -eq 1 ]; then
  say "+ rm .hibernating"
else
  rm -f .hibernating
  unset FROZEN_SINCE
fi
# The api is built from the image already on the NAS; a wake does not rebuild.
run $DCP up -d --no-build postgres redis api frontend minio import-worker
if [ "$DRY" -eq 1 ]; then
  say "+ wait for $PG healthy and the api /healthz"
else
  tries=0
  until [ "$($DOCKER inspect -f '{{.State.Health.Status}}' "$PG")" = "healthy" ]; do
    tries=$((tries + 1)); [ "$tries" -le 60 ] || { echo "postgres not healthy after 5 min" >&2; exit 1; }
    sleep 5
  done
  sleep 15
fi

# ── 2. schema guard ───────────────────────────────────────────────
step 2 "schema — the guard must say 'schema OK <rev>'"
if [ "$DRY" -eq 1 ]; then
  say "+ $DOCKER exec bibliohack-api bibliohack ops check-schema   (exit 3 = drift: do step 3, then rebuild the crawler)"
else
  $DOCKER exec bibliohack-api bibliohack ops check-schema || {
    say "schema drift: migrations pending (step 3 applies them); the crawler needs a rebuild afterwards"
    REBUILD=1
  }
fi

# ── 3. migrate ────────────────────────────────────────────────────
step 3 "migrate — blocking phase now, online phase detached (infra/deploy/migrate.sh)"
run sh infra/deploy/migrate.sh

# ── 4. warm ───────────────────────────────────────────────────────
step 4 "warm — prewarm the 4 GB hot set and the facet cubes before any crawl job runs"
run $DOCKER exec bibliohack-api bibliohack ops prewarm
if [ "$DRY" -eq 1 ]; then
  say "+ sleep $WARMUP   # api start-up cube warm-up; first requests are slow (12 s) on a cold process"
else
  sleep "$WARMUP"
fi

# ── 5. crawler ────────────────────────────────────────────────────
step 5 "crawler — restart policy back, one container, supercronic staggers the jobs"
if [ "$DRY" -eq 1 ]; then
  say "+ $DOCKER update --restart=unless-stopped bibliohack-crawler"
  say "+ $CDC up -d [--build if the schema drifted]   # never --remove-orphans"
else
  if [ "${REBUILD:-0}" -eq 1 ]; then
    $CDC up -d --build
  else
    $DOCKER update --restart=unless-stopped bibliohack-crawler >/dev/null 2>&1 || true
    $CDC up -d
  fi
  say "crawler up; first job fires on its next cron tick (CRAWL_RATE unchanged)"
fi

# ── 6. unsilence ──────────────────────────────────────────────────
step 6 "unsilence — expire the hibernation silence, alerts live again"
if [ "$DRY" -eq 1 ] || running "$ALERTMANAGER"; then
  if [ "$DRY" -eq 1 ]; then
    say "+ $DOCKER exec $ALERTMANAGER amtool silence expire <ids of: silence query -q 'alertname=~Biblio.*'>"
  else
    ids="$($DOCKER exec "$ALERTMANAGER" amtool --alertmanager.url=http://localhost:9093 silence query -q "alertname=~Biblio.*" || true)"
    for id in $ids; do
      $DOCKER exec "$ALERTMANAGER" amtool --alertmanager.url=http://localhost:9093 silence expire "$id"
    done
  fi
else
  say "no '$ALERTMANAGER' container here: expire the 'alertname=~Biblio.*' silence by hand"
fi

# ── 7. verify ─────────────────────────────────────────────────────
step 7 "verify — schema OK, frozen notice gone, then measure browse (< 1 s) by hand"
if [ "$DRY" -eq 1 ]; then
  say "+ check-schema; GET /api/status (frozen_since must be null); stats > $OUT_DIR/awake-$STAMP.txt"
else
  mkdir -p "$OUT_DIR"
  $DOCKER exec bibliohack-api bibliohack ops check-schema
  $DOCKER exec bibliohack-api python -c "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/api/status').read().decode())"
  { $DOCKER stats --no-stream --format 'table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}'; free -m; uptime; } | tee "$OUT_DIR/awake-$STAMP.txt"
fi
say ""
say "awake. Then follow the runbook §6: browse < 1 s, semantic in the previous range, alerts green."
