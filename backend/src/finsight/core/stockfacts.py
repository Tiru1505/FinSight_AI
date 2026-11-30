"""Plain one-year facts from daily prices, shared by the model stocks and the whole market."""

from __future__ import annotations

from datetime import date

import numpy as np

YEAR = 252
# Annualised volatility cut-offs for the plain-language label. A simple rule of thumb, not a rating.
CALM_BELOW, JUMPY_FROM = 0.18, 0.30


def summarise(bars: list[tuple[date, float | None, float | None]], spark: list[float] | None = None) -> dict:
    """`bars` are (date, close, adjusted close), oldest first."""
    out: dict = {"as_of": None, "price": None, "change": None, "change_pct": None, "spark": [], "year": None}
    rows = [(d, float(c), float(a)) for d, c, a in bars if c is not None and a is not None]
    if not rows:
        return out
    close = [c for _, c, _ in rows]
    adj = np.array([a for _, _, a in rows])
    out.update(as_of=rows[-1][0], price=close[-1], spark=[round(float(x), 4) for x in (spark or close)[-30:]])
    if len(rows) > 1:
        out.update(change=close[-1] - close[-2], change_pct=(close[-1] / close[-2] - 1) * 100)
    # One calendar year, the same window as the chart's "1 year" button.
    day = rows[-1][0]
    start = day.replace(year=day.year - 1, day=28) if (day.month, day.day) == (2, 29) else day.replace(year=day.year - 1)
    i = next(k for k, r in enumerate(rows) if r[0] >= start)
    if len(rows) - i >= 200 and (rows[i][0] - start).days <= 10:
        a, c = adj[i:], (close[i:] if spark is None else list(adj[i:]))
        r = a[1:] / a[:-1] - 1
        vol = float(np.std(np.diff(np.log(a)), ddof=1) * np.sqrt(YEAR))
        out["year"] = {
            "from": rows[i][0], "return_pct": float(a[-1] / a[0] - 1) * 100,
            "worst_fall_pct": float((a / np.maximum.accumulate(a) - 1).min()) * 100,
            "day_low_pct": float(np.percentile(r, 10)) * 100, "day_high_pct": float(np.percentile(r, 90)) * 100,
            "worst_day_pct": float(r.min()) * 100, "best_day_pct": float(r.max()) * 100,
            "low": float(min(c)), "high": float(max(c)), "volatility_pct": vol * 100,
            "mood": "calm" if vol < CALM_BELOW else "jumpy" if vol >= JUMPY_FROM else "moderate"}
    return out
