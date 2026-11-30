"""Things for the signed-in person: their stock list and a plain summary of each stock."""

from __future__ import annotations

from typing import Annotated

import numpy as np
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from finsight.api.deps import Principal, get_session, require_viewer
from finsight.core.errors import ApiError
from finsight.core.names import display_name
from finsight.db.models import DailyBar, Instrument, User, WatchlistItem

router = APIRouter(prefix="/api/v1", tags=["account"], dependencies=[Depends(require_viewer)])
SessionDep = Annotated[Session, Depends(get_session)]
YEAR = 252
# Annualised volatility cut-offs for the plain-language label. A simple rule of thumb, not a rating.
CALM_BELOW, JUMPY_FROM = 0.18, 0.30


class WatchlistIn(BaseModel):
    symbols: list[str] = Field(max_length=50)


def _symbols(session: Session, user_id: int) -> list[str]:
    return list(session.scalars(
        select(Instrument.symbol).join(WatchlistItem, WatchlistItem.instrument_id == Instrument.id)
        .where(WatchlistItem.user_id == user_id).order_by(WatchlistItem.position)))


@router.get("/watchlist", summary="My stock list")
def get_watchlist(session: SessionDep, me: Annotated[Principal, Depends(require_viewer)]) -> dict:
    # Local mode and the service key have no account; the page then remembers the list in the browser.
    if me.id is None:
        return {"symbols": [], "saved_to_account": False}
    return {"symbols": _symbols(session, me.id), "saved_to_account": True}


@router.put("/watchlist", summary="Replace my stock list (order is kept)")
def put_watchlist(session: SessionDep, me: Annotated[Principal, Depends(require_viewer)], body: WatchlistIn) -> dict:
    if me.id is None:
        raise ApiError(400, "no_account", "There is no account to save this list to in local mode.")
    wanted = list(dict.fromkeys(body.symbols))
    known = {s: i for s, i in session.execute(
        select(Instrument.symbol, Instrument.id).where(Instrument.symbol.in_(wanted)))}
    missing = [s for s in wanted if s not in known]
    if missing:
        raise ApiError(400, "unknown_symbol", f"Not available: {', '.join(m[:32] for m in missing[:5])}.")
    # Row lock: two quick saves from the same person can't interleave.
    session.execute(select(User.id).where(User.id == me.id).with_for_update())
    session.execute(delete(WatchlistItem).where(WatchlistItem.user_id == me.id))
    session.add_all([WatchlistItem(user_id=me.id, instrument_id=known[s], position=i) for i, s in enumerate(wanted)])
    session.commit()
    return {"symbols": wanted, "saved_to_account": True}


def _summary(inst: Instrument, bars: list) -> dict:
    out = {"symbol": inst.symbol, "name": display_name(inst.symbol), "market": inst.market, "kind": inst.kind,
           "currency": inst.currency, "as_of": None, "price": None, "change": None, "change_pct": None, "spark": [],
           "year": None}
    rows = [(d, float(c), float(a)) for d, c, a in bars if c is not None and a is not None]
    if not rows:
        return out
    close = [c for _, c, _ in rows]
    adj = np.array([a for _, _, a in rows])
    out.update(as_of=rows[-1][0], price=close[-1], spark=[round(x, 4) for x in close[-30:]])
    if len(rows) > 1:
        out.update(change=close[-1] - close[-2], change_pct=(close[-1] / close[-2] - 1) * 100)
    # One calendar year, the same window as the chart's "1 year" button.
    day = rows[-1][0]
    start = day.replace(year=day.year - 1, day=28) if (day.month, day.day) == (2, 29) else day.replace(year=day.year - 1)
    i = next(k for k, r in enumerate(rows) if r[0] >= start)
    if len(rows) - i >= 200 and (rows[i][0] - start).days <= 10:
        a, c = adj[i:], close[i:]
        r = a[1:] / a[:-1] - 1
        vol = float(np.std(np.diff(np.log(a)), ddof=1) * np.sqrt(YEAR))
        out["year"] = {
            "from": rows[i][0], "return_pct": float(a[-1] / a[0] - 1) * 100,
            "worst_fall_pct": float((a / np.maximum.accumulate(a) - 1).min()) * 100,
            "day_low_pct": float(np.percentile(r, 10)) * 100, "day_high_pct": float(np.percentile(r, 90)) * 100,
            "worst_day_pct": float(r.min()) * 100, "best_day_pct": float(r.max()) * 100,
            "low": min(c), "high": max(c), "volatility_pct": vol * 100,
            "mood": "calm" if vol < CALM_BELOW else "jumpy" if vol >= JUMPY_FROM else "moderate"}
    return out


@router.get("/overview", summary="Latest price and plain one-year facts for every stock")
def overview(session: SessionDep) -> dict:
    items = []
    for inst in session.scalars(select(Instrument).order_by(Instrument.market, Instrument.kind, Instrument.symbol)):
        bars = session.execute(select(DailyBar.session_date, DailyBar.close, DailyBar.adj_close)
                               .where(DailyBar.instrument_id == inst.id)
                               .order_by(DailyBar.session_date.desc()).limit(YEAR + 40)).all()
        items.append(_summary(inst, bars[::-1]))
    return {"items": items}
