# FinSight AI

An educational, **paper-trading only** stock intelligence platform for Indian and US
equities. It is not financial advice and has no connection to real-money execution.
Forecasts are research estimates with uncertainty, never promises.

## Status

| Phase | Scope | State |
|---|---|---|
| 0 | Inspect and plan | done |
| 1 | Reproducible data acquisition (yfinance) | **done** |
| 2 | PostgreSQL storage, Docker Compose | next (needs Docker Desktop) |
| 3–10 | API/UI, features, models, backtest, PPO, RAG, deployment | not started |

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

Run the tests (fully mocked, no network):

```bash
cd backend && ../.venv/Scripts/python -m pytest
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
