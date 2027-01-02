#!/bin/sh
# Schema migrations for a deploy. The CI deploy job runs this on the NAS, from
# the project directory, right after `docker compose up -d --build`.
#
# Two phases (backend/src/bibliohack/ops/domain/migration_plan.py):
#   1. blocking, inside the job: every pending migration up to the first one
#      marked `ONLINE = True`. A failure here fails the deploy.
#   2. online, in a detached container that outlives the job: from there to
#      the head. Only index builds CONCURRENTLY are marked online. They never
#      block the API, but on the 1.7M-row catalogue they take longer than the
#      job's 35 minutes (2026-12-12: the job was cancelled mid-build). When
#      nothing online is pending, the container exits at once.
#
# Watch it with `docker logs -f bibliohack-migrate-online`. When the schema
# moves, the crawler's schema guard alert (BiblioEsquemaDesincronizado) asks
# for the crawler rebuild.
set -eu

# DOCKER, DC and ADMIN (with the hibernation overlay while `.hibernating` exists).
. "$(dirname "$0")/compose.sh"
ONLINE=bibliohack-migrate-online

$ADMIN bibliohack ops migrate --phase blocking
# The rights of the API's role on the tables those migrations created.
$ADMIN bibliohack ops grant-api-access

# Read the vector index back into the OS page cache: a backfill can push it
# out, and then every new semantic search reads ~20k blocks from disk (5-50 s
# after migration 0026). A failure only costs speed, so it doesn't fail the
# deploy.
$ADMIN bibliohack ops prewarm || echo "prewarm failed; semantic search is slow until the cache warms"

if [ "$($DOCKER inspect -f '{{.State.Running}}' "$ONLINE" 2>/dev/null || echo false)" = "true" ]; then
  echo "online migrations from an earlier deploy are still running in $ONLINE; left alone."
  echo "anything newer waits for the next deploy (docker logs -f $ONLINE)"
  exit 0
fi
$DOCKER rm -f "$ONLINE" >/dev/null 2>&1 || true
$DC run -d --no-deps --name "$ONLINE" db-admin bibliohack ops migrate --phase online
# One-shot: never restarted, whatever the service's restart policy says.
$DOCKER update --restart=no "$ONLINE" >/dev/null
echo "online migration phase started: docker logs -f $ONLINE"
