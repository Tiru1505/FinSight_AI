#!/usr/bin/env bash
# Back up the FinSight Postgres database to backups/finsight-<UTC timestamp>.dump (custom format).
# Usage: scripts/backup.sh [compose file]   e.g. scripts/backup.sh docker-compose.prod.yml
# Keeps the newest 14 dumps. Chroma vectors are NOT backed up: rebuild them with `finsight-docs reindex`.
set -euo pipefail
COMPOSE_FILE="${1:-docker-compose.yml}"
cd "$(dirname "$0")/.."
mkdir -p backups
out="backups/finsight-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose -f "$COMPOSE_FILE" exec -T postgres \
  sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner' > "$out.partial"
mv "$out.partial" "$out"
echo "wrote $out ($(du -h "$out" | cut -f1))"
ls -1t backups/finsight-*.dump | tail -n +15 | xargs -r rm --
