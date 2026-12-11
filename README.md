# FinSight AI

An educational, **paper-trading only** stock intelligence platform for Indian and US
equities. It is not financial advice and has no connection to real-money execution.
Forecasts are research estimates with uncertainty, never promises.

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Inspect and plan | done |
| 1 | Reproducible data acquisition (yfinance) | done |
| 2 | PostgreSQL storage, Docker Compose | done |
| 3 | FastAPI + React dashboard shell | done |
| 4 | Features, time splits, baselines, leakage tests | done |
| 5 | XGBoost and LSTM, artifacts, job queue | done |
| 6 | Chronos-2 zero-shot | done |
| 5b | Model improvements: 21y data, market context, pooled model, significance, conformal | **done** |
| 7 | Backtesting (paper trading) | done |
| 7b | Forecast replay (hindcast) | done |
| 8 | PPO reinforcement-learning agent | done |
| 9 | Research assistant (Gemini + ChromaDB RAG) | done |
| 10 | Sign-in and roles, metrics, backups, production Docker, CI, deployment guide | done |
| 11 | Google sign-in, separate user and admin dashboards, personal stock lists | done |
| 12 | Every listed company, fetched and reviewed automatically each day | done |
| 13 | Qwen3-0.6B experiment (frozen language model + trained head) | **done** |

## Quick start (Windows, Python 3.13)

```bash
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -r backend/requirements.lock
.venv/Scripts/python -m pip install --no-deps -e backend
```

Download and validate ~5 years of daily bars for all 8 starter symbols:

```bash
.venv/Scripts/finsight-download
```

Other modes:

```bash
.venv/Scripts/finsight-download --dry-run              # fetch + validate, write nothing
.venv/Scripts/finsight-download --validate-existing    # re-check saved files offline
.venv/Scripts/finsight-download --symbols AAPL ^NSEI   # subset
.venv/Scripts/finsight-download --start 2022-01-01 --end 2025-12-31
.venv/Scripts/finsight-download --force                # replace today's snapshot on purpose
```

Exit status is `0` only if every requested symbol was fetched and passed validation;
symbols that succeeded are saved even when others fail.

## Database (Phase 2)

Needs Docker Desktop with WSL 2. Copy `.env.example` to `.env` (local-only defaults), then:

> The container listens on **127.0.0.1:5433**, so it doesn't clash with a native
> PostgreSQL on 5432. Use `127.0.0.1`, not `localhost`: on this Windows setup,
> `localhost` tries IPv6 first and the connection hangs.

```bash
docker compose up -d --wait
```

```bash
cd backend && ../.venv/Scripts/alembic upgrade head
```

```bash
.venv/Scripts/finsight-import
```

`finsight-import` verifies each raw snapshot's hash against its manifest, writes a
deterministic processed Parquet under `data/processed/bars/`, and upserts into
PostgreSQL. Rerunning it is a no-op. `--process-only` skips the database;
`--all-snapshots` imports every saved download, oldest first.

## API and dashboard (Phase 3)

Start Postgres first (above). Then, in two terminals from the repo root:

```bash
.venv/Scripts/uvicorn finsight.api.app:app --app-dir backend/src --host 127.0.0.1 --port 8000
```

```bash
npm --prefix apps/web install && npm --prefix apps/web run dev
```

Open http://127.0.0.1:5173. API docs: http://127.0.0.1:8000/docs.

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness (no DB needed) |
| `GET /ready` | DB reachable and migrations at head (503 otherwise) |
| `GET /api/v1/instruments?market=india\|usa` | Configured symbols with stored coverage and freshness |
| `GET /api/v1/market-data/{symbol}?start&end&limit` | Daily bars (inclusive dates, `limit` ≤ 5000, `next_start` paging) plus the snapshots that supplied them |

Every error uses `{"error": {"code", "message", "details", "request_id"}}`. If
`FINSIGHT_API_KEY` is set, `/api/v1` requires a matching `X-API-Key` header (a
local placeholder; real auth comes in Phase 10). Logs are JSON lines with a request ID.

The dashboard shows only real stored bars. A symbol with no data, an unreachable API
or a database that's down each get an explicit message, never placeholder numbers.

## Forecast baselines (Phase 4)

After migrating (`alembic upgrade head` from `backend/`) with Postgres running:

```bash
.venv/Scripts/finsight-forecast
```

For every symbol this builds causal features, makes the next-session log-return
target, splits chronologically (70/15/15 with purging), and evaluates the
persistence and historical-mean baselines. Each run and every prediction is saved;
the dashboard's **Forecast evaluation** panel and these routes show them:

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/forecasts?symbol=` | Runs from the latest batch with validation, walk-forward and (if opened) test metrics |
| `GET /api/v1/forecasts/{run_id}?segment=` | One run with its config, data snapshots and predictions |

The **test segment stays sealed** unless you pass `--evaluate-test`. Do that once,
after model choices are frozen.

## XGBoost, LSTM and background jobs (Phase 5)

`finsight-forecast` now evaluates four models on identical rows: persistence, historical
mean, XGBoost and an LSTM. Pick a subset with `--models xgboost lstm`. Fitted models are
written to `models/<batch_id>/<SYMBOL>/<model>/` (git-ignored), and their SHA-256 hashes
are stored with the run. A full run over 8 symbols takes several minutes on CPU.

**GPU:** the LSTM uses CUDA automatically when PyTorch can see an NVIDIA GPU (for
example in Google Colab or Kaggle); this machine runs on CPU. The device is recorded on
every run.

To run models from the dashboard, start the worker in a third terminal:

```bash
.venv/Scripts/finsight-worker
```

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/forecasts` | Queue a job `{"symbols": [...], "models": [...]?, "horizon": 1-5}`; returns 202 and never trains in the request |
| `GET /api/v1/forecast-jobs/{id}` | Job status, progress, the resulting batch and per-symbol outcome |

At most 5 jobs can be queued or running at once. Jobs can't open the sealed test set.

## Chronos-2 (Phase 6)

Amazon's pretrained Chronos-2, zero-shot (no training on our data), forecasting the
next session's log return from each symbol's own return history:

```bash
.venv/Scripts/finsight-forecast --models chronos2
```

It's **opt-in**: the default `finsight-forecast` doesn't run it. The first run downloads the
pinned `amazon/chronos-2` weights (478 MB, Apache-2.0) to `models/hf-cache/` (git-ignored;
delete the folder to free the space). It runs on CPU here and on CUDA when available.
Tests use a fake pipeline, so CI needs no download. To run the real-model smoke test:

```bash
cd backend && FINSIGHT_LIVE_CHRONOS=1 ../.venv/Scripts/python -m pytest tests/test_chronos2.py -k live
```

The dashboard lists the newest run of each model and warns if runs aren't comparable
(different data window or split dates).

## Qwen3-0.6B experiment (Phase 13)

Can a small language model read recent prices as text and forecast better? `qwen3_pooled`
writes each day's recent returns and indicators as an anonymous sentence (no company name,
ticker or date, so the model can't recall what happened), runs it through the first 14 of
28 layers of frozen `Qwen/Qwen3-0.6B-Base` (pinned revision, about 1.2 GB, Apache-2.0),
and trains a small head on the result for the point forecast and 10/50/90% quantiles.
One head is shared by all symbols, like `xgboost_pooled`.

```bash
.venv/Scripts/finsight-forecast --models qwen3_pooled historical_mean --data-until 2026-11-25
```

It's **opt-in** and slow on CPU (about 3 texts a second; the first full run took about
2 h 45 min). Embeddings are cached in `models/qwen-cache/` (git-ignored), so reruns are fast.
Sealed test rows are never embedded. `--data-until` repeats an earlier batch's data window,
so its split dates match and the runs are comparable.

**Result (validation 2021-03 to 2024-01):** it didn't beat the historical mean on any of
the 8 symbols. It came out 0 to 1.8% worse, and significantly worse on RELIANCE.NS and MSFT
(Diebold-Mariano p < 0.05). Direction accuracy was 48-55%. So no model here beats the mean
by more than about 1%. Tests use a stand-in encoder, so CI needs no download.

## How the models did, in pictures

These charts compare every model's forecast with what really happened. They use only
days the models never trained on: about 3 years, March 2021 to January 2024. The sealed
2024-2026 test set is not used. Each forecast is a guess at the next day's price change,
made the evening before.

**Apple, last 30 of those days.** The black line is the real daily change. The colored
lines are the models' guesses. They stay close to 0% while the real price swings up and
down, so no model can tell which days will rise or fall.

![Apple: real daily change vs each model's guess](docs/images/model-comparison/line-aapl.png)

<details>
<summary><b>The same line graph for the other 7</b> (Reliance, TCS, Infosys, Nifty 50, Microsoft, Nvidia, S&amp;P 500). Click to open.</summary>

**Reliance**

![Reliance: real daily change vs each model's guess](docs/images/model-comparison/line-reliance.png)

**TCS**

![TCS: real daily change vs each model's guess](docs/images/model-comparison/line-tcs.png)

**Infosys**

![Infosys: real daily change vs each model's guess](docs/images/model-comparison/line-infy.png)

**Nifty 50**

![Nifty 50: real daily change vs each model's guess](docs/images/model-comparison/line-nsei.png)

**Microsoft**

![Microsoft: real daily change vs each model's guess](docs/images/model-comparison/line-msft.png)

**Nvidia**

![Nvidia: real daily change vs each model's guess](docs/images/model-comparison/line-nvda.png)

**S&P 500**

![S&P 500: real daily change vs each model's guess](docs/images/model-comparison/line-gspc.png)

</details>

**The same days for Apple, one panel per model.** The gray bars are real changes, the
blue line is the guess, and the light-blue band is the model's 80% likely range.

![Apple: real vs predicted, one panel per model](docs/images/model-comparison/actual-vs-predicted-aapl.png)

**All 8 stocks.** Each gray dot is one stock and the blue dot is the average.

- **Misses:** no model makes smaller misses than the simple average (guessing the
  average past day). Qwen3 misses most, about 0.9% more.
- **Direction:** every model gets up or down right about 52% of the time, close to a
  coin flip. "No change" scores 48% only because it never guesses "up".
- **Ranges:** XGBoost, LSTM, Chronos-2 and Qwen3 have honest 80% likely ranges: they hold the
  real move about 80% of the time. The two simple guesses' ranges are a bit too wide (83%).

![Misses compared with the simple average](docs/images/model-comparison/model-error-vs-average.png)

![Up or down guessed right](docs/images/model-comparison/model-direction.png)

![Real move inside the 80% likely range](docs/images/model-comparison/model-range.png)

All models are compared on the same 706 or so trading days per stock. The Qwen run's
window starts one day earlier, so the charts use only the days every model shares. To
redraw the charts, see `scripts/charts/README.md`.

## Model improvements (Phase 5b)

- **History:** about 21 years (2005 to 2026; ^NSEI from Sept 2007), downloaded with
  `finsight-download --start 2005-01-01 --end 2026-11-26`.
- **features-v2** (the default; `--features v1` turns it off): own-market index returns,
  excess return, the other market's latest *already-closed* session (compared by UTC close
  time), opening gap, and a volatility-scaled return.
- **`xgboost_pooled`:** one model trained on every symbol's training rows, with a
  volatility-scaled target.
- **Shared split dates:** calendar boundaries are shared by all symbols, so re-running one
  symbol gives the same splits as a full run.
- **Every model vs the historical mean:** Diebold–Mariano p-value plus a block-bootstrap
  95% CI for the relative MAE change (`vs mean` column).
- **Calibrated intervals:** conformalised 80% intervals, calibrated only on walk-forward
  predictions realised before the validation period (`80% (calibrated)` column).

## Backtesting (Phase 7)

Paper trading only: nothing is sent to any broker.

```bash
.venv/Scripts/finsight-backtest
```

This runs six strategies per symbol over the latest forecast run's **validation** period
(the test set stays sealed): cash, buy-and-hold, a 200-day trend rule, volatility targeting
from trailing realised volatility, volatility targeting from a model's adaptively calibrated
80% ranges (`--forecast-model`, default chronos2), and the model's direction forecast.

- **Execution:** the signal is decided at close *t* from data up to *t* and filled at the open of *t+1*.
- **Costs:** fees plus slippage are illustrative assumptions per market (India 12/12 bp, US 1/1 bp,
  5 bp slippage), not real fee schedules.
- **Prices:** dividends are credited as cash on the ex-date; prices are split-adjusted. Long-only,
  with no leverage and a 5% rebalance band.
- **Metrics:** CAGR, volatility, Sharpe with its standard error, Sortino, max drawdown, exposure,
  trades, turnover and costs.

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/backtests` | `{"symbol", "forecast_model"?, "target_vol"?, "rebalance_band"?}`; runs in about a second, returns 201 |
| `GET /api/v1/backtests?symbol=` | Latest batch for the symbol |
| `GET /api/v1/backtests/{id}` | Metrics plus the daily equity curve |
| `GET /api/v1/backtests/{id}/csv` | Download the daily points |

## Forecast replay (Phase 7b)

Stand on a past date, forecast a month's daily path using only data up to then, and
compare with what happened. This is a testing tool (terminal and API only, not on the dashboard):

```bash
.venv/Scripts/finsight-replay --symbols ^GSPC --month 2024-03
```

```bash
.venv/Scripts/finsight-replay --year 2024
```

- **Models:** a random walk (5-year drift, 60-day volatility, normal) and zero-shot Chronos-2
  on log adjusted prices, each giving a 10–90% fan for every future trading day.
- **Scores:** the actual month-end's percentile in the forecast, whether it fell inside the 80%
  range, the share of days inside the range, median error and direction.
- **Test period:** replays that reach into the sealed test period (from 2024-01-12) are stored with
  `touches_test_period = true` and show a warning. Don't tune models on them.
- **API:** `POST /api/v1/replays` `{"symbol", "month", "cutoff"?, "models"?}` and `GET /api/v1/replays?symbol=&month=`.

## PPO agent (Phase 8)

```bash
.venv/Scripts/python -m pip install --no-deps -e "backend[rl]"
```

```bash
.venv/Scripts/finsight-rl
```

This trains a PPO agent (Stable-Baselines3) per symbol with three seeds by default
(`--seeds`, `--timesteps`) on the **training period only**, then evaluates each seed's
deterministic policy once on the validation period. The test period stays sealed.

- **Environment** (`finsight.rl.env.TradingEnv`, Gymnasium): HOLD / BUY (fully invested) /
  SELL (all cash). It observes features-v2 at the close (scaled on training dates only) plus
  the current weight. Orders fill at the next open using the backtester's own execution code,
  so costs, slippage, dividends and the cash limit are identical. Reward is
  100 × log equity change after costs.
- **Results:** saved as a backtest batch next to the six non-RL strategies, so they appear in
  the dashboard's Backtest panel as "PPO agent (RL)" (the median-Sharpe seed, with every seed's
  metrics recorded). Policies are saved under `models/rl/` (git-ignored).

## Research assistant (Phase 9)

`docker compose up -d --wait` now also starts **ChromaDB** on `127.0.0.1:8001`.

1. **Optional:** put your own Gemini key in `.env` (`GEMINI_API_KEY=...`, from
   https://aistudio.google.com/apikey). Without it, the assistant runs in **offline mode**
   (keyword-hashing search and an extractive mock answerer), so everything still works and
   is testable.
2. **Add documents you're allowed to use** (filings, results releases, permitted news) from the
   dashboard's **Research assistant → Documents** form, or from the terminal:

```bash
.venv/Scripts/finsight-docs add report.pdf --source-id infy-q2-fy27 --title "Infosys Q2 FY27 results" --publisher Infosys --published 2026-10-16 --symbols INFY.NS --license "Company press release, public; personal research use"
```

3. **Ask** on the dashboard, or with `finsight-docs ask "..."`.

How answers stay grounded:
- **Citations:** every claim is labelled *Document* (cites a passage [S1]), *App data* (cites
  FinSight's stored prices, forecasts or backtests [D1], via fixed read-only lookups) or
  *General*. Invented citations are removed and the claim is marked *Unsupported*.
- **Prompt injection:** retrieved text is treated as untrusted data. Instruction-like text is
  flagged on upload and in answers.
- **Honest gaps:** missing evidence, old or undated documents and stale prices are stated
  explicitly. No investment advice.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/assistant/status` | Active provider and model, whether a key is set (never the key), vector store health |
| `POST /api/v1/assistant/query` | `{"question", "symbols"?}` returns a cited answer, sources, app data and warnings |
| `GET / POST /api/v1/documents`, `DELETE /api/v1/documents/{source_id}` | List, upload (multipart, with a rights note) and delete (database + vectors) |

Tests never call Gemini: they use a fake client and offline providers.

## Sign-in, operations and deployment (Phase 10)

**Sign-in is required by default.** There are no built-in accounts, so create your own admin first
(the password is asked for at a prompt, at least 12 characters):

```bash
.venv/Scripts/finsight-users create you@example.com --role admin
.venv/Scripts/finsight-users create friend@example.com --role viewer   # read-only
.venv/Scripts/finsight-users list
```

For purely local use you can turn sign-in off with `FINSIGHT_AUTH=disabled` in `.env`; the
dashboard then shows "Local mode".

- **Roles:** viewers see everything and can ask the assistant; only admins can re-run models
  and backtests, run replays, and add or delete documents.
- **Sessions:** HttpOnly, SameSite=Strict cookie; only a hash of the token is stored. Login
  attempts are rate-limited; POST/DELETE requests from other sites are rejected.
- **Metrics:** `GET /ops/metrics` (admin) gives request counts and p50/p95 latency per route,
  job counts, documents and active sessions. Every request is logged as JSON with a request id.
- **Vectors:** `finsight-docs reindex` rebuilds Chroma from the chunks in Postgres.
- **Backups:** `scripts/backup.ps1` / `scripts/backup.sh` and the matching restore scripts. See
  [docs/backup-and-recovery.md](docs/backup-and-recovery.md).
- **Production:** `docker-compose.prod.yml` runs Caddy (automatic HTTPS), nginx with security
  headers, the API (migrations on start), the worker, Postgres and Chroma. Step-by-step guide
  with cost and secret notes: [docs/deployment.md](docs/deployment.md). Nothing has been deployed.
- **Security model:** [docs/security.md](docs/security.md).
- **CI:** `.github/workflows/ci.yml` runs migrations, `alembic check`, the backend tests against
  Postgres, the frontend build, and (on pushes) the production image builds. No secrets needed.

| Env variable | Default | Meaning |
|---|---|---|
| `FINSIGHT_AUTH` | `required` | `disabled` = no sign-in (local only) |
| `FINSIGHT_SESSION_HOURS` | `12` | Session lifetime |
| `FINSIGHT_COOKIE_SECURE` | `false` | `true` behind HTTPS (forced in production) |
| `FINSIGHT_API_DOCS` | `true` | `/docs` and `/openapi.json` (off in production) |
| `FINSIGHT_API_KEY` | unset | Optional admin service key, sent as `X-API-Key` |

## Two dashboards (Phase 11)

- **`/` for everyone:** pick your own stocks, kept in a list you can hide. Each stock has four tabs in plain
  words: Overview, Can it be predicted?, What if I invested?, and Ask a question.
- **`/admin` for admins:** Overview (system health), People (approve accounts, set roles), Models,
  Backtests, Documents and Data. The detailed tables live here. The API enforces admin access too.
- **Google sign-in:** optional; see [docs/google-sign-in.md](docs/google-sign-in.md).

## Every listed company, every day (Phase 12)

`finsight-worker` fetches both markets when the US market opens (9:30 am New York) and again when the India
market opens (9:15 am India), checks the data and writes a plain review. It retries
hourly after a problem, waits out holidays, and catches up after the computer was off. The worker and
Docker must be running.

- **India:** NSE's official free feed. No key needed.
- **US:** your own free Massive key in `MASSIVE_API_KEY`. Admins only.
- **Pages:** *Market today* (rises, falls, most traded, search) for everyone; *Admin → Daily data* for runs.
- **Any company** can be opened and added to My stocks. A year of prices loads the first time it's opened.

```bash
.venv/Scripts/finsight-market status
.venv/Scripts/finsight-market fetch --market india
.venv/Scripts/finsight-market names india EQUITY_L.csv   # company names, from NSE's list you download yourself
```

Sources, rules and checks: [docs/market-data.md](docs/market-data.md).

## Tests

No network is needed. Database tests run when `TEST_DATABASE_URL` is set (it's in
`.env.example`) and Postgres is up; otherwise they're skipped.

```bash
cd backend && ../.venv/Scripts/python -m pytest
```

```bash
npm --prefix apps/web run build
```

## Starter universe

| Market | Symbols | Saved under |
|---|---|---|
| India (NSE, INR, Asia/Kolkata) | RELIANCE.NS, TCS.NS, INFY.NS, ^NSEI | `data/raw/india/` |
| USA (USD, America/New_York) | AAPL, MSFT, NVDA, ^GSPC | `data/raw/usa/` |

See [data/README.md](data/README.md) for file layout, provenance, caveats and recovery,
and [docs/technical-decisions.md](docs/technical-decisions.md) for verified versions and choices.

## Data licensing

yfinance is an **unofficial** library that reads Yahoo Finance. Use the data for
personal, research or educational purposes only, and check Yahoo's terms before any
redistribution or commercial use. Downloaded market data is git-ignored and never committed.
