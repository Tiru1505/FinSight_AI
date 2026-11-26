# Data

Everything here except `.gitkeep` files is git-ignored. Regenerate it with
`finsight-download` (see the root README).

## Layout

```
data/raw/<market>/<SAFE_NAME>/<SAFE_NAME>_1d_<start>_<end_exclusive>_<YYYYMMDD>.csv
                                                                     .parquet        (if pyarrow works)
                                                                     .manifest.json
data/raw/_summaries/download_summary_<UTC timestamp>.json
data/processed/        (reproducible transforms; starts in Phase 2/4)
```

`SAFE_NAME`: `^NSEI` → `IDX_NSEI`, `RELIANCE.NS` → `RELIANCE_NS`.
`<YYYYMMDD>` is the UTC download date, so a new day's download never replaces an older
snapshot. A same-day rerun validates the existing file instead of re-downloading;
`--force` replaces it deliberately.

## What a raw snapshot contains

The CSV/Parquet is the provider response **exactly as returned** by
`yf.Ticker(symbol).history(start, end, interval="1d", auto_adjust=False, actions=True, repair=False)`:

- `Date`: tz-aware midnight in the exchange's zone (e.g. `2024-06-03 00:00:00+05:30`).
- `Open`, `High`, `Low`, `Close`: **split-adjusted but not dividend-adjusted.** Yahoo
  rescales history after every split even with `auto_adjust=False`, so these are not
  as-traded prices (NVDA shows 121.00 on 2024-06-07, though it traded near 1,210 that day).
- `Adj Close`: the provider's split- and dividend-adjusted close.
- `Volume`, `Dividends`, `Stock Splits`.

Raw files are never edited, forward-filled or repaired. Cleaning belongs in a
reproducible transform that writes to `data/processed/`.

## Conventions

- **Session date**: the exchange-local trading date (`Date` converted to the instrument
  zone, then the calendar date). It is not a UTC instant. India and US sessions are
  never aligned by date.
- **Two price views**: OHLC (split-adjusted) for simulated fills, and `adj_close`
  for return and forecast targets. Never mix them in one feature set without naming it.
- **Missing sessions**: holidays, suspensions and provider omissions are left as gaps.
  Validation reports gaps over 5 calendar days as warnings.

## Manifest fields

Symbol, market, exchange, currency, timezone; requested and returned date bounds;
UTC download time; exact provider parameters; yfinance/pandas/Python versions;
retry attempts and errors; raw and normalized columns; index treatment; null counts;
validation errors, warnings and stats; and SHA-256 and size of every file.
`--validate-existing` re-runs validation and checks the CSV hash against the manifest.

## Known observations (download of 2026-11-26)

- **Splits**: RELIANCE.NS 2:1 on 2024-10-28, NVDA 10:1 on 2024-06-10. Because Yahoo
  split-adjusts OHLC, there is **no** price jump on those dates. Validation warns if a
  future snapshot does show a jump of about the split ratio.
- **Correction (2026-11-27):** Phase 1 docs and v1 manifests wrongly called OHLC
  "unadjusted". The data was always split-adjusted; only the wording was wrong.
- **^NSEI** has one fewer row than the NSE equities: Yahoo has no index bar for
  2026-01-15 although TCS/INFY/RELIANCE have one. Left as-is (no invented row).
- **^NSEI volume** is 0 on the most recent bar. Yahoo's index volume is unreliable;
  don't use it as a feature.

## Caveats

- yfinance is unofficial and offers no SLA. Yahoo may change or rate-limit responses.
- Yahoo history can be **revised** and is not point-in-time; it has no delisted-stock
  or historical-constituent coverage. Don't treat it as survivorship-bias-free.
- A bar downloaded before the exchange's close (plus 30 minutes) is flagged as a
  possibly incomplete live session.

## Recovery

| Problem | What to do |
|---|---|
| A symbol failed (rate limit, network) | Rerun with `--symbols <that symbol>`; other symbols are already saved. Raise `--pause` if Yahoo rate-limits. |
| `empty response` / permanent error | Check the symbol on finance.yahoo.com: it may be renamed or delisted. |
| Hash mismatch in `--validate-existing` | The file was edited after download. Delete that snapshot set and download again. |
| Parquet warning | CSV is complete; install `pyarrow` to get Parquet too. |
| Yahoo unavailable | You can import a manually downloaded, provider-approved CSV later via the provider interface. Never fabricate or silently substitute data. |
