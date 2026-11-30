"""Review one day's whole-market data: is it trustworthy, and what happened?

Plain rules only, no AI: the same data always gives the same review.
"""

from __future__ import annotations

from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from finsight.db.models import DailyBar, Instrument, ListedCompany, MarketBar
from finsight.market.sources import Day

# Movers are shown only for stocks with real trading: a 1-rupee stock moving 1 paisa isn't news.
MIN_TURNOVER = {"india": 5e7, "usa": 5e6}  # Rs 5 crore / $5 million
EXTREME_PCT = 20.0  # NSE's widest daily price band for most stocks
SPIKE, SPIKE_DAYS = 10.0, 10


def _check(key: str, label: str, status: str, detail: str, examples: list | None = None) -> dict:
    return {"key": key, "label": label, "status": status, "detail": detail, "examples": (examples or [])[:12]}


def build_review(session: Session, day: Day) -> dict:
    """Call after the day's bars are stored."""
    rows = session.execute(
        select(ListedCompany.id, ListedCompany.symbol, ListedCompany.name, ListedCompany.segment, MarketBar.close,
               MarketBar.prev_close, MarketBar.volume)
        .join(MarketBar, MarketBar.company_id == ListedCompany.id)
        .where(ListedCompany.market == day.market, MarketBar.session_date == day.session)).all()
    prior_date = session.scalar(
        select(func.max(MarketBar.session_date)).join(ListedCompany, ListedCompany.id == MarketBar.company_id)
        .where(ListedCompany.market == day.market, MarketBar.session_date < day.session,
               MarketBar.source == day.source))
    prior = dict(session.execute(
        select(MarketBar.company_id, MarketBar.close).join(ListedCompany, ListedCompany.id == MarketBar.company_id)
        .where(ListedCompany.market == day.market, MarketBar.session_date == prior_date)).all()) if prior_date else {}

    stocks = [{"symbol": r.symbol, "name": r.name or r.symbol, "segment": r.segment, "close": r.close,
               "change_pct": (r.close / r.prev_close - 1) * 100 if r.prev_close else None,
               "turnover": r.close * (r.volume or 0), "volume": r.volume} for r in rows]
    moved = [s for s in stocks if s["change_pct"] is not None]
    up = sum(s["change_pct"] > 0 for s in moved)
    down = sum(s["change_pct"] < 0 for s in moved)
    # Extreme moves are often splits or bonuses, so they go to the checks, not to the winners list.
    liquid = [s for s in moved if s["turnover"] >= MIN_TURNOVER[day.market] and s["segment"] == "main"
              and abs(s["change_pct"]) <= EXTREME_PCT + 0.5]
    med = median(s["change_pct"] for s in moved) if moved else None

    def top(key, reverse=True, n=10):
        return sorted(liquid, key=lambda s: s[key], reverse=reverse)[:n]

    listed, got = len(day.listings), len(rows)
    checks: list[dict] = []

    answered = (listed - len(day.unanswered)) / listed if listed else 0
    checks.append(_check("coverage", "Every listed company was asked for", "ok" if answered >= .97 else "warn" if answered >= .9 else "bad",
                         f"{listed - len(day.unanswered):,} of {listed:,} had an answer; {got:,} traded on this day.", day.unanswered))
    if day.stated_listed:
        off = abs(listed - day.stated_listed) / day.stated_listed
        checks.append(_check("listing", "Company list matches the exchange's own count",
                             "ok" if off <= .02 else "warn" if off <= .1 else "bad",
                             f"We found {listed:,}; the exchange says {day.stated_listed:,}."))
    share = got / listed if listed else 0
    checks.append(_check("traded", "A normal number of stocks traded", "ok" if share >= .6 else "warn" if share >= .3 else "bad",
                         f"{share:.0%} of listed stocks have a price for this day."))
    bad = len(day.rejected)
    checks.append(_check("prices", "Prices make sense", "ok" if bad <= max(5, .005 * listed) else "warn" if bad <= .03 * listed else "bad",
                         f"{bad:,} impossible prices were left out." if bad else "No impossible prices.", day.rejected))
    if day.stated_up is not None and day.stated_down is not None and up + down and day.stated_up + day.stated_down:
        ours, theirs = up / (up + down), day.stated_up / (day.stated_up + day.stated_down)
        gap = abs(ours - theirs)
        checks.append(_check("breadth", "Our rise/fall count agrees with the exchange", "ok" if gap <= .03 else "warn" if gap <= .08 else "bad",
                             f"We see {ours:.0%} rising; the exchange sees {theirs:.0%}."))
    if prior:
        by_id = {r.id: r for r in rows}
        both = [(r, prior[i]) for i, r in by_id.items() if i in prior]
        gone = len(prior) - len(both)
        checks.append(_check("dropout", "Stocks from the last session are still here", "ok" if gone <= .05 * len(prior) else "warn",
                             f"{gone:,} of {len(prior):,} stocks that traded on {prior_date} did not trade on this day."))
        if day.market == "india":  # NSE states yesterday's close itself, so ours can be checked against it
            odd = [r.symbol for r, p in both if r.symbol not in day.actions and r.prev_close and abs(r.prev_close / p - 1) > .005]
            checks.append(_check("continuity", "Yesterday's closing prices line up", "ok" if len(odd) <= .02 * len(both) else "warn",
                                 f"{len(odd):,} differ. Splits and bonuses do this, and so do corrections." if odd else "All match.", odd))
    big = sorted((s for s in moved if abs(s["change_pct"]) > EXTREME_PCT), key=lambda s: -abs(s["change_pct"]))
    if day.actions:
        checks.append(_check("actions", "Splits and bonuses handled", "ok",
                             f"{len(day.actions)} took effect on this day; their change is measured against the adjusted price.",
                             [f"{k}: {v['text']}" for k, v in day.actions.items()]))
    checks.append(_check("extreme", "Very large moves", "ok" if len(big) <= .01 * max(1, len(moved)) else "warn",
                         f"{len(big):,} moved more than {EXTREME_PCT:.0f}%. Often a split, bonus or new listing, so they're kept out of the top lists."
                         if big else f"None moved more than {EXTREME_PCT:.0f}%.",
                         [f"{s['symbol']} {s['change_pct']:+.1f}%" for s in big]))

    avg = (select(MarketBar.company_id, func.avg(MarketBar.volume).label("v"), func.count().label("n"))
           .where(MarketBar.session_date < day.session,
                  MarketBar.company_id.in_(select(ListedCompany.id).where(ListedCompany.market == day.market)))
           .group_by(MarketBar.company_id).having(func.count() >= SPIKE_DAYS).subquery())
    usual = {i: float(v) for i, v in session.execute(select(avg.c.company_id, avg.c.v)) if v}
    ids = {r.symbol: r.id for r in rows}
    spikes = sorted(({**s, "times": s["volume"] / usual[ids[s["symbol"]]]} for s in liquid
                     if s["volume"] and ids[s["symbol"]] in usual and s["volume"] >= SPIKE * usual[ids[s["symbol"]]]),
                    key=lambda s: -s["times"])[:10]

    diffs, compared = [], 0
    suffix = ".NS" if day.market == "india" else ""
    ref = dict(session.execute(select(Instrument.symbol, DailyBar.close).join(DailyBar, DailyBar.instrument_id == Instrument.id)
                               .where(Instrument.market == day.market, DailyBar.session_date == day.session)).all())
    for s in stocks:
        other = ref.get(s["symbol"] + suffix)
        if other:
            compared += 1
            if abs(s["close"] / other - 1) > .005:
                diffs.append(f"{s['symbol']} {s['close']:.2f} vs {other:.2f}")
    if compared:
        checks.append(_check("second_source", "Prices agree with Yahoo", "ok" if not diffs else "warn",
                             f"Compared {compared} stocks; {len(diffs)} differ by more than 0.5%.", diffs))

    verdict = "bad" if any(c["status"] == "bad" for c in checks) else "check" if any(c["status"] == "warn" for c in checks) else "good"
    if not moved:
        sentence = "Prices are in, but there is no earlier day to compare with yet."
    else:
        tone = "a strong day" if up > 2 * down else "a weak day" if down > 2 * up else "more up than down" if up > down else "more down than up"
        sentence = (f"{up:,} stocks rose and {down:,} fell: {tone}. "
                    f"The middle stock moved {med:+.2f}%.")
    return {"verdict": verdict, "sentence": sentence,
            "counts": {"listed": listed, "traded": got, "up": up, "down": down, "flat": len(moved) - up - down},
            "median_change_pct": med, "gainers": top("change_pct"), "losers": top("change_pct", reverse=False),
            "active": top("turnover"), "unusual_volume": spikes, "checks": checks, "source": day.source}
