#!/usr/bin/env bash
# Restore a dump made by backup.sh. This REPLACES the current database contents.
# Usage: scripts/restore.sh backups/finsight-20261127T120000Z.dump [compose file]
# Stop the api and worker first so nothing writes during the restore.
set -euo pipefail
DUMP="${1:?usage: restore.sh DUMP [compose file]}"
COMPOSE_FILE="${2:-docker-compose.yml}"
cd "$(dirname "$0")/.."
read -r -p "Replace the database with $DUMP? Type 'restore' to continue: " ok
[ "$ok" = "restore" ] || { echo "cancelled"; exit 1; }
docker compose -f "$COMPOSE_FILE" exec -T postgres \
  sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction' < "$DUMP"
echo "restored. Next: run 'finsight-docs reindex' so the vector store matches the restored documents."
