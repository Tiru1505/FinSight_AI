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

## D11: API (Phase 3)

- FastAPI 0.165.0, Pydantic 2.14, uvicorn 0.54. App factory with a `lifespan` that owns
  the engine; sync SQLAlchemy sessions through a `yield` dependency.
- Versioned `/api/v1`; ops routes `/health` (liveness) and `/ready` (DB plus Alembic
  head check) stay unversioned and unauthenticated.
- One error schema for every failure. Database outages map to 503
  `database_unavailable`, not 500.
- The symbol path parameter is validated by regex and `limit` is capped at 5000. Dates
  are inclusive session dates; paging uses `next_start` (keyset on `session_date`).
- Tests use `starlette.testclient` with `httpx` 0.29. Starlette now prints a deprecation
  warning suggesting `httpx2`. I haven't installed it yet: it needs checking as a
  package first.

## D12: Dashboard (Phase 3)

- React 19.3.1, Vite 8.3.8, TypeScript 7.0.2, Lightweight Charts 5.3.0 (v5 `addSeries`
  API, checked against the local typings). All versions pinned exactly (`save-exact`)
  and at least about two weeks old; Vite 8.4.0 was skipped because it came out a day earlier.
- The Vite dev server proxies `/api`, `/health` and `/ready` to `127.0.0.1:8000`, so the
  browser uses one origin. CORS allows only the local dev origins.
- Session dates go to the chart as `YYYY-MM-DD` business days, so nothing is shifted by
  timezone. Missing OHLC values become whitespace points, never zeros.
- StrictMode double mounting exposed an ordering bug (series removed after the chart
  was destroyed). The series cleanup now checks that the chart is still alive.

## D13: Correction: Yahoo OHLC is split-adjusted

With `auto_adjust=False`, Yahoo's Open/High/Low/Close are **split-adjusted
retroactively but not dividend-adjusted** (verified: NVDA close is 121.00 on
2024-06-07, the day before its 10:1 split; RELIANCE shows no 2:1 jump on 2024-10-28).
Phases 1 and 2 described these as "unadjusted". The data was never wrong, only the
wording. It's corrected in the manifest (v2), the processed sidecar, the API
`price_views` and the dashboard labels. Consequences:
- No as-traded historical prices are available from this provider. Backtests treat
  OHLC as split-adjusted share prices, which is consistent across history.
- Validation now warns if a future snapshot shows a close drop of about the split
  ratio on a split date, meaning Yahoo stopped adjusting.

## D14: Features, target and splits (Phase 4)

- **Features (`features-v1`)**: log returns over 1, 5 and 20 sessions; 20-session volatility;
  gaps to the 20- and 50-session SMA; Wilder RSI(14); MACD(12,26,9) histogram divided
  by price; daily range divided by close; 20-session log-volume z-score (equities only,
  because index volume is unreliable). All are trailing windows using rows up to t. Warm-up
  NaNs are kept and then dropped explicitly, with the count recorded on the run.
- Return features use `adj_close`; the range uses split-adjusted OHLC divided by close, which
  is scale-free. Split boundaries need no special handling because both series are continuous
  across splits (see D13).
- **Target**: `fwd_logret_h` = log(adj_close[t+h] / adj_close[t]), counted in sessions. The default
  is h = 1. `target_date` records the session whose close realises the label.
- **Splits**: per instrument, on its own session calendar. 70/15/15 chronological. Training rows
  whose label is realised on or after the validation start are purged (and likewise between
  validation and test); there's an optional embargo. Walk-forward evaluation uses 5 expanding
  folds over train+validation only.
- **Sealed test set**: test is scored only with `--evaluate-test`, refitting on train+validation;
  each run records `test_evaluated`.

## D15: Baselines and metrics (Phase 4)

- Persistence (log return 0) and historical mean (mean of training log returns). Quantiles
  (q10/q50/q90) are the point forecast plus empirical training-residual quantiles.
- Metrics on the log-return scale: MAE and RMSE (also in bp); directional accuracy only over
  non-zero forecasts (undefined for persistence, shown as n/a, not 0); the share of up days as
  the base rate; pinball loss per quantile; 80% interval coverage.
- First real run (2026-11-27, validation): the two baselines are nearly identical on every symbol
  (MAE 46–164 bp), because mean daily returns are tiny compared with daily noise. 80% coverage
  ranges from 80% to 94%, so intervals fitted on the longer, more volatile training period run
  wide on validation. Direction accuracy for the mean model is 43–57%, close to the base rate.
  These are the numbers the Phase 5 models have to beat on the same rows.

## D16: Forecast storage and API (Phase 4)

- Migration 0002 adds `forecast_runs` (one model × one instrument). It records the model and
  version, target and horizon, feature and split config, split boundaries, the snapshot ids
  behind the bars, row, warm-up and purge counts, fitted params, metrics as JSONB, runtime,
  hardware and the git commit (with `-dirty`). It also adds `forecast_predictions` (PK run,
  segment, cutoff date; a CHECK enforces target_date > session_date). Runs created together
  share a `batch_id`.
- Read-only routes for now (`GET /api/v1/forecasts`, `GET /api/v1/forecasts/{run_id}`). Runs are
  created by the CLI, because training must not happen inside request handlers.
- A dashboard chart created while hidden (zero width) kept the minimum bar spacing and squeezed
  the data to the right edge. Both charts now re-fit when their container first gets a real width.
- Correction: the Phase 2 summary said 10,963 bars were imported. The real total is
  **9,963** (4 × 1,255 + 3 × 1,236 + 1,235); the per-symbol counts were always correct.

## D17: Model contract extension (Phase 5)

- `fit(train, history)` / `predict(rows, history)`. `history` holds only session_date and
  feature columns for every session with complete features. It never contains `y` or
  `target_date` (tested). Sequence models may read rows up to the cutoff only; a test fills
  every row after the cutoff with absurd values and checks the predictions don't change.
- Early stopping for both models uses a purged chronological slice inside the training
  rows (the last 15%), so the outer validation segment stays a clean comparison set.
- Transforms (the LSTM feature scaler and target standardisation) are fitted on training
  rows only and saved with the model.

## D18: XGBoost and LSTM (Phase 5)

- **Versions:** xgboost 3.4.1 and torch 2.15.0 (CPU wheel from PyPI). Both are the newest releases
  at least four weeks old (checked against PyPI upload dates). scikit-learn isn't used.
- **XGBoost:** `reg:squarederror` gives the point forecast; one `reg:quantileerror` model with
  `quantile_alpha=[0.1, 0.5, 0.9]` (checked against the XGBoost docs) gives the intervals.
  Quantiles are sorted per row so they never cross. Trees are shallow and regularised
  (depth 3, eta 0.03, subsample and colsample 0.8, min_child_weight 20). Rounds are chosen by
  early stopping, then the model is refit on all training rows. `nthread` is fixed at 4 for
  reproducibility. Gain importance is stored with the caveat that it isn't causal.
- **No hyperparameter search yet:** a search must run on walk-forward folds inside train+validation,
  never on test. Fixed, conservative settings avoid tuning to noise on this small sample.
- **LSTM:** 30-session lookback, 1 layer of 32 hidden units, dropout 0.1; outputs a point forecast
  (MSE) and q10/q50/q90 (pinball loss). Adam with learning rate 1e-3, batch 64, up to 60 epochs,
  patience 8, best weights restored. Seeded (`random`, numpy, torch, and a generator for batch
  order) with `torch.use_deterministic_algorithms(True, warn_only=True)`; repeated fits give
  identical predictions (tested). The training curve, best epoch, training time, inference
  latency per row and device are stored on the run.
- **Device:** `auto` picks CUDA when available, otherwise CPU. This laptop has no CUDA (D6),
  so all runs here are CPU and say so; the same code runs unchanged on a Colab or Kaggle GPU.
- **Sanity check:** on synthetic AR(1) returns (phi = 0.6), both models beat the
  historical-mean baseline on validation MAE (tested). On a pure random walk they don't,
  which is the expected result. This shows the models can learn when there's signal, and
  that the evaluation doesn't hand them signal that isn't there.
- **Artifacts:** `models/<batch_id>/<SYMBOL>/<model>/fit_for_validation/` (and
  `fit_for_test/` after `--evaluate-test`), with SHA-256 hashes recorded in `params.artifacts`.

## D19: Job queue (Phase 5)

- `forecast_jobs` (migration 0003) is a PostgreSQL-backed queue. The `finsight-worker` process claims
  jobs with `SELECT ... FOR UPDATE SKIP LOCKED`, updates `progress`, and records the batch,
  per-symbol outcomes and errors. It uses the job id as the batch id, so job and runs link up
  directly. Jobs left `running` for more than 2 hours are marked failed on worker start.
- I chose this over Celery or Redis because it needs no new service, survives API restarts, and is
  enough for one user. Revisit it in Phase 10 if concurrency grows.
- `POST /api/v1/forecasts` only validates input and enqueues (202 plus `Location`). It accepts
  configured symbols only, models from a fixed list, horizon 1–5, at most 5 pending jobs (429
  beyond that), and can't open the sealed test set.

### First real results (2026-11-27, validation segment, all 8 symbols)

| | Persistence / mean | XGBoost | LSTM |
|---|---|---|---|
| Validation MAE vs historical mean | baseline | -0.2% to +3.0% | +0.4% to +2.1% |
| 80% coverage, indices | 92–93% | 86–87% | 86–87% |
| 80% coverage, stocks | 80–94% | 81–87% | 74–85% |

- **Neither model beats the baselines on point accuracy.** That's the expected outcome for
  next-day returns on 5 years of data with technical features, and I'm reporting it as found.
  There's no tuning against these numbers. XGBoost's intervals are better calibrated than the
  baselines' on the indices. The LSTM's intervals are too narrow on TCS (74%) and AAPL (78%).
- **Runtime:** a full run over 8 symbols × 4 models × (5 walk-forward folds + 1 validation fit)
  took 90 seconds on CPU. XGBoost took 2.5–7.5 s and the LSTM 4–7.5 s per symbol.
- **Reproducibility:** re-running INFY.NS from the dashboard (worker job) produced identical metrics.

## D20: Chronos-2 zero-shot (Phase 6)

- **Package:** `chronos-forecasting` 2.3.2 (PyPI, 2026-09-08). Declared constraints: Python >=3.10,
  torch >=2.2,<3, transformers >=4.41,<6, accelerate >=1.1,<2, numpy >=1.21,<3, einops >=0.7,<1,
  pandas >=2,<4. Its install pulled very new transitive releases, so I pinned versions at least
  two weeks old: transformers 5.22.2, accelerate 1.15.0, huggingface_hub 2.4.0 (`pip check` clean).
- **API** (checked in the installed source, not older examples):
  `Chronos2Pipeline.from_pretrained(id, revision=, cache_dir=, device_map=, dtype=)` and
  `predict_quantiles(list_of_1d_contexts, prediction_length, quantile_levels)` returning
  quantiles shaped (n_variates, prediction_length, n_q) plus the mean.
- **Weights:** `amazon/chronos-2` at HF commit `29ec3766d36d6f73f0696f85560a422f50e8498c`, one
  478 MB `model.safetensors`, Apache-2.0. Cached in `models/hf-cache/` (git-ignored). Downloaded
  2026-11-27 with your explicit approval.
- **Setup:** zero-shot and univariate. The context is the symbol's own daily log returns up to and
  including the cutoff (at most 1,024 sessions, at least 64), indexed by session order, so there's no
  invented regular calendar and no forward-fill. Horizon 1 only. Point forecast = model mean; q10/q50/q90
  are the model's quantiles (sorted). float32, CPU here, CUDA when available.
- **Opt-in:** the default `finsight-forecast` doesn't run it, so it can't trigger a surprise download.
  Tests use a fake pipeline matching the documented shapes, plus an opt-in live smoke test
  (`FINSIGHT_LIVE_CHRONOS=1`), which passed.
- **Not done (deliberately):** covariates or multivariate input (for example index returns as a
  covariate for stocks) and cross-learning. Each is a separate experiment that has to beat the
  univariate run on the same rows. Fine-tuning is out of scope.

### Results (2026-11-27, validation, same split dates as the other models)

| Symbol | Mean baseline MAE (bp) | XGBoost | LSTM | Chronos-2 | 80% coverage: mean / XGB / LSTM / Chronos-2 |
|---|---|---|---|---|---|
| RELIANCE.NS | 83.8 | +0.1% | +1.1% | +0.3% | 86 / 86 / 84 / 82 |
| TCS.NS | 94.9 | +0.0% | +2.1% | +0.0% | 80 / 81 / 74 / 79 |
| INFY.NS | 107.6 | +0.0% | +0.3% | +0.4% | 84 / 82 / 83 / 80 |
| ^NSEI | 46.5 | -0.3% | +1.8% | +0.5% | 92 / 86 / 87 / 82 |
| AAPL | 98.7 | +0.5% | +2.4% | +0.3% | 86 / 84 / 78 / 80 |
| MSFT | 100.7 | +2.9% | +0.3% | +0.8% | 88 / 87 / 85 / 75 |
| NVDA | 162.7 | +3.0% | +1.8% | +0.5% | 94 / 87 / 85 / 79 |
| ^GSPC | 53.0 | +0.2% | +2.9% | +0.1% | 93 / 87 / 86 / 84 |

- **Point accuracy:** Chronos-2 doesn't beat the baselines either (+0.0% to +0.8% MAE), but it is
  the most consistent non-baseline model: it never falls more than 0.8% behind, while XGBoost and the
  LSTM reach +3%.
- **Intervals:** these are its strength. Its 80% coverage is 75–84%, closest to the 80% target on
  6 of 8 symbols, and on ^GSPC and NVDA the upper-quantile pinball loss drops by about 15–18% versus
  the mean baseline (11.0 vs 13.4 and 36.6 vs 43.1). Zero-shot, it captures volatility levels, not direction.
- **Direction accuracy** equals the share of up days on 7 of 8 symbols, because it mostly predicts a
  small positive drift. TCS is 52.3% against a 43.2% up share, but that's one result out of 8 symbols ×
  several models on about 176 days, so it isn't evidence of skill without a significance test.
- **Cost:** about 49 s per symbol (about 1,000 rolling forecasts, 68 ms each on CPU); 6.5 minutes for all 8.
