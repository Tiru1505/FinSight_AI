# Security model

FinSight is a small, private research tool. It has no real-money features, so the main risks are
leaked data (documents, accounts, API keys), someone else spending your Gemini quota, and someone
changing your runs. This page lists what is in place and what is left to you.

## Accounts and sessions

- **Roles:** `admin` (everything) and `viewer` (read the dashboard, ask the assistant). Re-running
  models or backtests, replays, and uploading or deleting documents need an admin. The UI hides those
  controls for viewers, and the API enforces it (403).
- **Google sign-in** (optional): server-side code flow with state, nonce and PKCE. New people wait for an
  admin by default. Accounts are linked by email only where Google runs the mailbox. No Google tokens are
  stored. See [google-sign-in.md](google-sign-in.md).
- **Admin dashboard:** admins can't remove their own access or the last admin. Turning an account off
  ends its sessions.
- **No default accounts.** Create them with `finsight-users create EMAIL --role admin|viewer`. The
  password is typed at a prompt and never written to logs, shell history or the database.
- **Passwords:** at least 12 characters, hashed with scrypt (N=2^15, r=8, p=1, random 16-byte salt) from
  Python's standard library and compared in constant time.
- **Sessions:** a random 256-bit token in an `HttpOnly`, `SameSite=Strict` cookie (`Secure` in
  production). Only its SHA-256 is stored, so a database leak doesn't hand out live sessions. They
  expire after `FINSIGHT_SESSION_HOURS` (default 12). Signing out deletes the row. Changing a password or
  disabling a user ends all their sessions.
- **Login abuse:** the API allows 8 failed attempts per 15 minutes per IP and per email (in memory, per
  process), and nginx adds 10 requests a minute per IP on the login route. Wrong email and wrong
  password give the same message.
- **CSRF:** `SameSite=Strict`, plus an `Origin`/`Referer` check on every POST and DELETE.
- **Service key:** `FINSIGHT_API_KEY` (optional) is an admin credential for scripts and
  `/ops/metrics`, sent as `X-API-Key`. Treat it like a root password.
- **Local mode:** `FINSIGHT_AUTH=disabled` makes every request a local admin. Use it only on your own
  machine with the API bound to 127.0.0.1. The production compose file forces `required`.

## Network and headers (production)

- Only Caddy listens publicly (80 redirects to 443). Postgres, Chroma, the API and the worker are on the
  private compose network. In development they bind to 127.0.0.1.
- nginx sends `Content-Security-Policy` (scripts only from the same origin, no framing),
  `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy` and `Permissions-Policy`. Caddy
  adds HSTS. `/ops/*` returns 404 through the proxy.
- OpenAPI docs are off in production (`FINSIGHT_API_DOCS=false`).
- Containers run as non-root users with `no-new-privileges`.

## Secrets

- Secrets live only in `.env` (dev) or `.env.prod` (server, `chmod 600`). Both are git-ignored and
  excluded from Docker build contexts. CI needs no secrets.
- The API reports whether a Gemini key is set, never the key. Request logs contain method, route, status,
  timing and request id, but not bodies, cookies or headers.
- If a key leaks: revoke it at the provider first, then replace it in the env file and restart.

## The research assistant

Retrieved documents are untrusted. Their text is wrapped and labelled as data, instruction-like text is
flagged on upload and in answers, invented citations are removed, and the model has no tools beyond fixed
read-only lookups. See D25 in [technical-decisions.md](technical-decisions.md). Only upload documents you
have the right to use.

## What's not covered

- No multi-factor sign-in, password reset by email, or account lockout notifications.
- Rate limits and metrics are per process. Keep `API_WORKERS=1` or put a shared store (Redis) in front if
  you scale out.
- No web application firewall, intrusion detection, or automatic OS patching. Keep the VM updated
  (`unattended-upgrades` on Ubuntu) and rebuild images regularly for base-image security fixes.
- Market data comes from Yahoo through an unofficial library. Don't expose FinSight publicly or
  redistribute that data.
