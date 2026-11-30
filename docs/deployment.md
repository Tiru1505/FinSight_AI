# Deploying FinSight AI on one Linux VM

This is a recipe, not something that has been run for you. Following it creates cloud resources
that **cost money**. FinSight is an educational, paper-trading tool; keep it private to you and the
people you invite.

## What runs

```
internet ──443──> caddy (TLS, Let's Encrypt) ──> web (nginx: SPA + /api proxy, security headers)
                                                   └──> api (FastAPI, migrations on start)
                                                          ├──> postgres 17 (volume pgdata)
                                                          └──> chroma 1.5.9 (volume chromadata)
                  worker (forecast jobs, same image as api)
```

Only Caddy publishes ports (80 and 443). Postgres, Chroma, the API and `/ops/metrics` are reachable
only on the private compose network. Everything is in [`docker-compose.prod.yml`](../docker-compose.prod.yml).

## 1. Pick a VM

- **Size:** 2 vCPU and 4 GB RAM is the minimum for serving plus Chronos-2 inference on CPU.
  Retraining all models (`finsight-forecast`, `finsight-rl`) is more comfortable with 4 vCPU / 8 GB.
  Train on your PC or Colab and serve from a small VM if you want to keep it cheap.
- **Disk:** 30 GB or more. The API image is about 2 GB (CPU torch), the Chronos weights about 480 MB,
  and 21 years of daily data for 8 symbols is small.
- **OS:** Ubuntu 24.04 LTS with Docker Engine and the compose plugin
  (https://docs.docker.com/engine/install/ubuntu/).
- **Any provider works** (Hetzner, DigitalOcean, AWS Lightsail/EC2, GCP, Azure). No GPU is needed.

### Cost notes (check current prices yourself)

- **VM:** a 2–4 vCPU, 4–8 GB VM is typically in the range of tens of US dollars a month. Use the
  provider's own price calculator, and set a **billing alert** before you create anything.
- **Disk snapshots and off-site backups:** usually small, charged per GB per month.
- **Egress:** a dashboard for a few people uses very little.
- **Gemini:** billed per token by Google. A personal research assistant with short questions is
  usually cheap, but set a budget or quota in Google Cloud / AI Studio. Without a key the assistant
  runs in offline mode at no cost.
- **Domain:** a domain or subdomain is needed for TLS. The certificate itself is free.
- Stop or delete the VM when you're not using it. A stopped VM may still bill for disk and IP.

## 2. DNS and firewall

1. Point an `A` (and `AAAA` if you have IPv6) record, for example `finsight.example.com`, at the VM.
2. Allow inbound **22** (SSH, your IP only if possible), **80** and **443**. Block everything else.
   Use SSH keys, not passwords.

## 3. Secrets

Create `.env.prod` on the server only. Never commit it, and never put secrets in the image or in
`docker-compose.prod.yml`.

```bash
git clone https://github.com/Tiru1505/FinSight_AI.git && cd FinSight_AI
cp .env.example .env.prod
chmod 600 .env.prod
```

Edit `.env.prod`:

| Variable | Value |
|---|---|
| `FINSIGHT_DOMAIN` | `finsight.example.com` (**required**) |
| `POSTGRES_PASSWORD` | a long random value, e.g. `openssl rand -base64 32` (**required**) |
| `GEMINI_API_KEY` | optional; leave empty for offline mode |
| `FINSIGHT_API_KEY` | optional; a long random value that acts as an admin service key (scripts, metrics). Keep it on the server |
| `FINSIGHT_SESSION_HOURS` | optional, default 12 |
| `CODE_VERSION` | optional, e.g. `$(git rev-parse --short HEAD)`, recorded with every model run |

The compose file forces `FINSIGHT_AUTH=required`, `FINSIGHT_COOKIE_SECURE=true` and
`FINSIGHT_API_DOCS=false`, and sets the allowed origin to `https://$FINSIGHT_DOMAIN`. The dev values
in `.env.example` (`DATABASE_URL`, `TEST_DATABASE_URL`) are ignored by the prod stack.

## 4. Start it

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
docker compose -f docker-compose.prod.yml --env-file .env.prod ps
```

The first build downloads about 1 GB of Python wheels. The API container runs
`alembic upgrade head` before serving; the worker waits until migrations are at head.
Caddy gets a certificate on first request (DNS must already point at the VM).

Check `https://finsight.example.com/ready`: it should report `"status": "ready"`.

## 5. Create your admin account

There are no default accounts. Run this in a terminal (it asks for the password twice and never
echoes it):

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod exec api finsight-users create you@example.com --role admin
```

Add read-only users with `--role viewer`. `finsight-users list | set-password | disable | enable`
manage them; `set-password` and `disable` end that user's sessions.

For Google sign-in, add `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `FINSIGHT_ADMIN_EMAILS` to `.env.prod`
and register `https://YOUR-DOMAIN/api/v1/auth/google/callback`. See [google-sign-in.md](google-sign-in.md).

## 6. Load data and models

All commands run inside the API container (`docker compose ... exec api <command>`):

```bash
finsight-download --start 2005-01-01      # Yahoo via yfinance: personal/educational use only
finsight-import
finsight-forecast                          # baselines, XGBoost, LSTM; add --models chronos2 for Chronos-2
finsight-backtest
finsight-docs add /app/data/report.pdf ... # or upload from the dashboard as an admin
```

Market data, model artifacts and Chroma vectors can all be re-created from these commands, so
the one thing you can't lose is **Postgres** (accounts, documents, run history). See
[backup-and-recovery.md](backup-and-recovery.md).

## 7. Updating

```bash
git pull
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

Back up first (`scripts/backup.sh docker-compose.prod.yml`). Migrations run automatically.

## 8. Monitoring

- **Logs:** every request is logged as one JSON line with a request id (also returned as
  `X-Request-ID`): `docker compose -f docker-compose.prod.yml logs -f api`.
- **Health:** `/health` (process up) and `/ready` (database reachable and migrated) are public;
  point an uptime checker at `/ready`.
- **Metrics:** `/ops/metrics` (admin only, not exposed through nginx) gives request counts,
  status classes and p50/p95 latency per route, forecast job counts, document count, assistant
  questions in the last 24 hours and active sessions. Set `FINSIGHT_API_KEY` in `.env.prod`
  (a long random value) and read it from the VM:

  ```bash
  docker compose -f docker-compose.prod.yml --env-file .env.prod exec api python -c "import os,urllib.request as u; print(u.urlopen(u.Request('http://127.0.0.1:8000/ops/metrics', headers={'X-API-Key': os.environ['FINSIGHT_API_KEY']})).read().decode())"
  ```

  Counters reset on restart and are per process; ship the JSON logs to a log service for history.

## What this recipe does not do

- No high availability: one VM, one Postgres. Restore from backups if the VM is lost.
- No email (password resets are done by an admin with `finsight-users set-password`).
- No real-money trading, broker connection, or investment advice, by design.
