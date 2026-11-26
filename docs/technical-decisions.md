# Technical decisions

## Environment (verified 2026-11-26)

| Item | Value |
|---|---|
| OS | Windows 11 Home |
| Python | 3.13.7 in `.venv` (3.10 is end-of-life since Oct 2026) |
| Node | 20.20.0, npm 10.8.2 (for Phase 3) |
| CPU / RAM | 16 threads, 15.2 GB |
| GPU | AMD Radeon 860M **integrated**, 512 MB dedicated VRAM (shares system RAM). No NVIDIA/CUDA. |
| Docker | not installed (needed from Phase 2) |

## D1: Repo location

`C:\Users\tirup\dev\finsight-ai`, outside OneDrive, so syncing doesn't lock
`.venv`, Parquet files or model caches.

## D2: Pinned dependencies

Direct dependencies are pinned in `backend/pyproject.toml`; the full transitive set
is in `backend/requirements.lock` (`pip freeze`). Phase 1 versions:
yfinance 1.8.0, pandas 3.1.1, numpy 2.5.5, pyarrow 26.0.1, pytest 9.2.0.

## D3: yfinance API (checked against current docs and the installed package)

- Source: https://ranaroussi.github.io/yfinance/reference/yfinance.price_history.html
- `history(start, end, interval, prepost, actions=True, auto_adjust=True, back_adjust,
  repair, keepna, rounding, timeout, raise_errors)`. `start` is inclusive, `end` is **exclusive**.
- In 1.8.0, `raise_errors` is **deprecated** (it emits a DeprecationWarning). Instead
  we set `yf.config.debug.hide_exceptions = False` so errors raise instead of being swallowed.
- With `auto_adjust=False, actions=True` a single-ticker `Ticker.history` returns flat
  columns `Open, High, Low, Close, Adj Close, Volume, Dividends, Stock Splits` and a
  tz-aware index in the exchange zone (observed for AAPL, RELIANCE.NS and ^NSEI).
  The normalizer still handles MultiIndex columns (the `yf.download` shape) and a
  missing `Adj Close`.
- The CLI's `--end` is the inclusive last calendar day; the provider receives `end + 1 day`.

## D4: Provider boundary

`MarketDataProvider.fetch_daily(symbol, start, end_exclusive) -> FetchResult` is the
only thing the pipeline depends on. Errors are classified as transient (retried with
exponential backoff: 2 s, 4 s) or permanent (empty response, unknown/delisted symbol:
not retried). Requests run sequentially with a pause between symbols.

## D5: No database in Phase 1

Raw files plus manifests are the source of truth until Phase 2 imports them into
PostgreSQL.

## D6: GPU strategy (affects Phases 5, 6 and 8)

You asked to use GPUs for training. On this laptop:

- **CUDA is not available.** The Radeon 860M is an integrated AMD GPU. Most of the
  stack (PyTorch CUDA builds, XGBoost `device="cuda"`, and Chronos-2's recommended
  path) targets NVIDIA.
- AMD's ROCm PyTorch builds for Windows cover only some Radeon/Ryzen AI chips; I
  haven't verified support for the 860M, and with 512 MB of dedicated VRAM it
  wouldn't beat the 16-thread CPU on models this small. `torch-directml` exists but
  lags PyTorch releases and doesn't support every operation.
- **Plan:** all training code takes a `device` setting (`auto` | `cpu` | `cuda`) and
  picks CUDA when present. Locally everything runs on CPU, which is enough for
  XGBoost, a small LSTM, a small PPO and zero-shot Chronos-2 on 8 symbols × ~1,250 days.
  For GPU runs, the same code runs on a free CUDA notebook (Google Colab or Kaggle)
  or a rented cloud GPU, reading the same data snapshot and writing the same run
  metadata. Hardware and runtime are recorded with every run.
- **Note on PPO:** Stable-Baselines3 PPO with a small MLP policy usually runs as fast
  or faster on CPU; the GPU mainly helps the LSTM, Chronos-2 and any fine-tuning.
- I'll re-check this in Phase 5 before adding model dependencies.

## D7: Storage schema (Phase 2)

- Versions: SQLAlchemy 2.1.9 (typed `Mapped`/`mapped_column` ORM), Alembic 1.20.1,
  psycopg 3.3.9 (URL scheme `postgresql+psycopg://`), PostgreSQL 17 Docker image.
  Upsert uses `sqlalchemy.dialects.postgresql.insert(...).on_conflict_do_update(...)`
  (checked against the SQLAlchemy 2.1 PostgreSQL dialect docs).
- Tables: `instruments`, `data_snapshots` (provenance: raw path and SHA-256, processed
  content hash, transform version, requested and returned bounds, download time, full
  manifest as JSONB), `daily_bars` (PK `(instrument_id, session_date)`, FK to the
  snapshot that supplied the current values).
- Missing provider values stay NULL. CHECK constraints (positive prices,
  high >= low/open/close, low <= open/close, volume >= 0) apply to the values present.
- All timestamps are `timestamptz` (UTC). `session_date` is an exchange-local `date`.
- A constraint naming convention keeps Alembic migrations deterministic;
  `alembic check` runs in the DB tests to catch drift between models and migrations.
- Users, forecasts, backtests and documents are added in the phases that use them.

## D8: Import semantics

- Idempotent: a snapshot is identified by `(instrument, raw SHA-256)`; reimporting it is a no-op.
- Revisions: a newer download updates a bar only if a value actually changed
  (`IS DISTINCT FROM`). An older download never overwrites a newer one. Every
  snapshot file stays on disk, so any earlier view can be rebuilt.
- Snapshots that fail validation are rejected. Each snapshot imports in its own transaction.

## D9: Raw → processed reproducibility

`bars-v1` transform: normalize → canonical columns → typed (float64, nullable Int64
volume). Its content hash is SHA-256 over the transform version, the column names and
`pandas.util.hash_pandas_object`. It hashes content rather than file bytes, because
Parquet metadata can differ between library versions. Reprocessing compares hashes
and refuses to overwrite on a mismatch.

## D10: Docker on Windows Home

- Docker Desktop on Windows Home needs WSL 2. It was installed on 2026-11-27, and the
  engine (29.6.2) now runs on the `docker-desktop` WSL distro.
- A native `postgresql-x64-17` Windows service already listens on 5432. It is left
  untouched; the FinSight container publishes on **127.0.0.1:5433**.
- Connection strings use `127.0.0.1`, not `localhost`: with Docker Desktop, `localhost`
  tries `::1` first and hangs until the connect timeout (measured 8.1 s vs 0.05 s).
  Engines also set `connect_timeout` so a missing database fails fast.
- Verified image: `postgres:17` → PostgreSQL 17.12 (Debian).
