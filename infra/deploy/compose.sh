# Sourced, never executed: the compose command lines of a deploy.
#
#   . infra/deploy/compose.sh      # from the project directory
#   $DC up -d --build              # the main stack (prod + hibernation overlay)
#   $ADMIN bibliohack ops migrate  # as the owner of the database, then gone
#   $CDC up -d                     # the crawler
#
# While the marker file `.hibernating` exists (its content is the freeze date,
# YYYY-MM-DD), DC includes docker-compose.hibernate.yml. That is what keeps a
# green push from waking a hibernated system: CI's deploy and migrate.sh both
# come through here. `wake.sh` removes the marker.
DOCKER="${DOCKER:-/usr/local/bin/docker}"
HIBERNATION_MARKER="${HIBERNATION_MARKER:-.hibernating}"

DC="$DOCKER compose -f docker-compose.prod.yml"
CDC="$DOCKER compose -f docker-compose.crawler.yml"
if [ -f "$HIBERNATION_MARKER" ]; then
  FROZEN_SINCE="$(tr -d '[:space:]' <"$HIBERNATION_MARKER")"
  export FROZEN_SINCE
  DC="$DC -f docker-compose.hibernate.yml"
fi
# One-off commands that need the owner of the database. The api has no such rights.
ADMIN="$DC run --rm -T db-admin"
