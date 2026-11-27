#!/bin/sh
# api:    apply migrations (idempotent), then serve with uvicorn behind the web proxy.
#         One worker by default: login rate limits and /ops/metrics are per process.
# worker: wait until migrations are at head, then run the forecast job worker.
# Anything else is executed as-is, e.g. `finsight-users create you@example.com --role admin`.
set -eu
cd /app
case "${1:-api}" in
  api)
    alembic -c backend/alembic.ini upgrade head
    exec uvicorn finsight.api.app:app --host 0.0.0.0 --port 8000 \
      --workers "${API_WORKERS:-1}" --proxy-headers --forwarded-allow-ips "*" --no-server-header
    ;;
  worker)
    until alembic -c backend/alembic.ini current 2>/dev/null | grep -q "(head)"; do
      echo "waiting for migrations..."; sleep 3
    done
    exec finsight-worker
    ;;
  *)
    exec "$@"
    ;;
esac
