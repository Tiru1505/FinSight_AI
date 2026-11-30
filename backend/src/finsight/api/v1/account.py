"""Things for the signed-in person: their stock list and a plain summary of each stock."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from finsight.api.deps import Principal, get_session, require_viewer
from finsight.core.errors import ApiError
from finsight.api.v1.market import company_key, company_summary, find_company
from finsight.core.names import display_name
from finsight.core.stockfacts import YEAR, summarise
from finsight.db.models import DailyBar, Instrument, ListedCompany, User, WatchlistCompany, WatchlistItem

router = APIRouter(prefix="/api/v1", tags=["account"], dependencies=[Depends(require_viewer)])
SessionDep = Annotated[Session, Depends(get_session)]


class WatchlistIn(BaseModel):
    symbols: list[str] = Field(max_length=50)


def _symbols(session: Session, me: Principal) -> list[str]:
    rows = list(session.execute(
        select(WatchlistItem.position, Instrument.symbol).join(Instrument, Instrument.id == WatchlistItem.instrument_id)
        .where(WatchlistItem.user_id == me.id)))
    rows += [(pos, company_key(c)) for pos, c in session.execute(
        select(WatchlistCompany.position, ListedCompany)
        .join(ListedCompany, ListedCompany.id == WatchlistCompany.company_id).where(WatchlistCompany.user_id == me.id))
        if c.market != "usa" or me.role == "admin"]
    return [sym for _, sym in sorted(rows, key=lambda r: r[0])]


@router.get("/watchlist", summary="My stock list")
def get_watchlist(session: SessionDep, me: Annotated[Principal, Depends(require_viewer)]) -> dict:
    # Local mode and the service key have no account; the page then remembers the list in the browser.
    if me.id is None:
        return {"symbols": [], "saved_to_account": False}
    return {"symbols": _symbols(session, me), "saved_to_account": True}


@router.put("/watchlist", summary="Replace my stock list (order is kept)")
def put_watchlist(session: SessionDep, me: Annotated[Principal, Depends(require_viewer)], body: WatchlistIn) -> dict:
    if me.id is None:
        raise ApiError(400, "no_account", "There is no account to save this list to in local mode.")
    wanted = list(dict.fromkeys(body.symbols))
    known = {s: i for s, i in session.execute(
        select(Instrument.symbol, Instrument.id).where(Instrument.symbol.in_(wanted)))}
    companies = {k: c for k in wanted if k not in known and (c := find_company(session, k, me))}
    missing = [s for s in wanted if s not in known and s not in companies]
    if missing:
        raise ApiError(400, "unknown_symbol", f"Not available: {', '.join(m[:32] for m in missing[:5])}.")
    # Row lock: two quick saves from the same person can't interleave.
    session.execute(select(User.id).where(User.id == me.id).with_for_update())
    session.execute(delete(WatchlistItem).where(WatchlistItem.user_id == me.id))
    session.execute(delete(WatchlistCompany).where(WatchlistCompany.user_id == me.id))
    for i, sym in enumerate(wanted):
        session.add(WatchlistItem(user_id=me.id, instrument_id=known[sym], position=i) if sym in known
                    else WatchlistCompany(user_id=me.id, company_id=companies[sym].id, position=i))
    session.commit()
    return {"symbols": wanted, "saved_to_account": True}


def _summary(inst: Instrument, bars: list) -> dict:
    return {"symbol": inst.symbol, "name": display_name(inst.symbol), "market": inst.market, "kind": inst.kind,
            "currency": inst.currency, "source": "models", **summarise([tuple(b) for b in bars])}


@router.get("/overview", summary="Latest price and plain one-year facts for every stock")
def overview(session: SessionDep, me: Annotated[Principal, Depends(require_viewer)],
             local: Annotated[str, Query(max_length=2000)] = "") -> dict:
    items = []
    for inst in session.scalars(select(Instrument).order_by(Instrument.market, Instrument.kind, Instrument.symbol)):
        bars = session.execute(select(DailyBar.session_date, DailyBar.close, DailyBar.adj_close)
                               .where(DailyBar.instrument_id == inst.id)
                               .order_by(DailyBar.session_date.desc()).limit(YEAR + 40)).all()
        items.append(_summary(inst, bars[::-1]))
    if me.id is None:  # no account: the browser remembers the list and sends it
        for key in dict.fromkeys(local.split(",")[:50]):
            if c := find_company(session, key, me):
                items.append(company_summary(session, c))
    # The person's own whole-market companies come along, so the page needs one request.
    for c in session.scalars(select(ListedCompany).join(WatchlistCompany, WatchlistCompany.company_id == ListedCompany.id)
                             .where(WatchlistCompany.user_id == me.id).order_by(WatchlistCompany.position)):
        if c.market != "usa" or me.role == "admin":
            items.append(company_summary(session, c))
    return {"items": items}
