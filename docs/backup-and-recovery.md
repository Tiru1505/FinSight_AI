# Backup and recovery

## What needs backing up

| Data | Where | Back up? | How to get it back |
|---|---|---|---|
| Accounts, sessions, documents and chunks, forecast/backtest/replay runs, assistant audit log | PostgreSQL (`pgdata` volume) | **Yes**: the only thing that can't be re-created | `scripts/restore.*` |
| Raw market data snapshots | `data/raw` | Optional | `finsight-download` (Yahoo may revise history; snapshots record hashes) |
| Model artifacts | `models/` | Optional | `finsight-forecast`, `finsight-rl` (seeded, so results are close but not bit-identical across machines) |
| Chronos-2 weights | `models/hf-cache` | No | Downloaded again on first use, pinned to a commit |
| Document vectors | ChromaDB (`chromadata` volume) | No | `finsight-docs reindex` rebuilds them from the chunks in Postgres |
| Secrets | `.env` / `.env.prod` | Keep in a password manager, not with the backups | Re-enter by hand |

## Back up

The scripts write a compressed `pg_dump` (custom format) to `backups/` (git-ignored) and keep the 14
newest.

```bash
scripts/backup.sh                              # Linux/macOS, dev stack
scripts/backup.sh docker-compose.prod.yml      # production stack
```

```powershell
.\scripts\backup.ps1
```

On a server, schedule it daily (`crontab -e`):

```
15 2 * * * cd /home/you/FinSight_AI && scripts/backup.sh docker-compose.prod.yml >> backups/backup.log 2>&1
```

A backup on the same disk is not a backup. Copy `backups/` off the machine (for example to object
storage with `rclone`, or download it), and encrypt it if it leaves your control: dumps contain
password hashes, documents and email addresses.

## Restore

1. Stop writers: `docker compose -f <file> stop api worker`.
2. Restore (asks you to type `restore`; replaces the current contents):

   ```bash
   scripts/restore.sh backups/finsight-20261127T120000Z.dump [docker-compose.prod.yml]
   ```

   ```powershell
   .\scripts\restore.ps1 backups\finsight-20261127T120000Z.dump
   ```

3. Start again: `docker compose -f <file> up -d`. The API applies any newer migrations.
4. Rebuild vectors: `finsight-docs reindex` (inside the API container in production).

**Test your restores.** The dump from 2026-11-27 was restored into a scratch database and checked
(42,963 daily bars, migration 0007) before this guide was written. Repeat that every few months:

```bash
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" restore_check'
docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d restore_check --no-owner' < backups/<file>.dump
docker compose exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" restore_check'
```

## Other failures

- **Chroma volume lost or corrupted:** `finsight-docs reindex`. With Gemini embeddings this re-embeds
  every chunk, which costs a little API usage.
- **Switched embedding provider** (offline hashing ↔ Gemini): run `finsight-docs reindex`. Vectors go to a
  separate collection per embedder and are never mixed.
- **Lost admin password:** on the server, `finsight-users set-password you@example.com`.
- **Migration failed on start:** the API exits and the old schema is untouched (each migration runs in a
  transaction). Check `docker compose logs api`, fix, and start again; restore if needed.
