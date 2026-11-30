"""Whole-market pages: today's review, company search and company details.

US data is for admins only: the owner's data licence doesn't allow showing it to other people.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from finsight.api.deps import Principal, get_session, require_admin, require_viewer
from finsight.core.errors import ApiError
from finsight.core.names import display_name
from finsight.core.stockfacts import summarise
from finsight.db.models import Instrument, ListedCompany, MarketBar, MarketFetch, MarketReview
from finsight.market import service

router = APIRouter(prefix="/api/v1/market", tags=["market"], dependencies=[Depends(require_viewer)])
SessionDep = Annotated[Session, Depends(get_session)]
Me = Annotated[Principal, Depends(require_viewer)]
Market = Literal["india", "usa"]
PREFIX = {"india": "IN", "usa": "US"}
MARKET_OF = {v: k for k, v in PREFIX.items()}
CURRENCY = {"india": "INR", "usa": "USD"}


def allow(market: str, me: Principal) -> None:
    if market == "usa" and me.role != "admin":
        raise ApiError(403, "forbidden", "US market data is available to admins only.")


def company_key(c: ListedCompany) -> str:
    return f"{PREFIX[c.market]}:{c.symbol}"


def find_company(session: Session, key: str, me: Principal) -> ListedCompany | None:
    code, _, symbol = key.partition(":")
    market = MARKET_OF.get(code)
    if not market or not symbol:
        return None
    allow(market, me)
    return session.scalar(select(ListedCompany).where(ListedCompany.market == market, ListedCompany.symbol == symbol))


def company_summary(session: Session, c: ListedCompany) -> dict:
    bars = session.execute(select(MarketBar.session_date, MarketBar.close, MarketBar.prev_close)
                           .where(MarketBar.company_id == c.id)
                           .order_by(MarketBar.session_date.desc()).limit(300)).all()[::-1]
    closes = service.adjusted_closes([(d, x) for d, x, _ in bars], c.actions, c.market == "india")
    out = summarise([(b[0], b[1], a) for b, a in zip(bars, closes)], spark=closes)
    if bars and bars[-1][2]:  # corrected for splits and bonuses when it was fetched
        prev = bars[-1][2]
        out.update(change=bars[-1][1] - prev, change_pct=(bars[-1][1] / prev - 1) * 100)
    return {"symbol": company_key(c), "name": c.name or _instrument_names().get((c.market, c.symbol)) or c.symbol,
            "market": c.market, "kind": "equity", "currency": CURRENCY[c.market], "source": "market", **out}


def _instrument_names() -> dict:
    from finsight.core.names import NAMES
    return {("india", k[:-3]) if k.endswith(".NS") else ("usa", k): v for k, v in NAMES.items() if not k.startswith("^")}


@router.get("/review", summary="The latest daily review for a market")
def review(session: SessionDep, me: Me, market: Market = "india", day: date | None = None) -> dict | None:
    allow(market, me)
    stmt = select(MarketReview).where(MarketReview.market == market)
    r = session.scalars((stmt.where(MarketReview.session_date == day) if day else stmt)
                        .order_by(MarketReview.session_date.desc()).limit(1)).first()
    if r is None:
        return None
    return {"market": market, "session_date": r.session_date, "created_at": r.created_at,
            "expected_session": service.expected_session(market, service.last_open(service._now())), **r.report}


@router.get("/companies", summary="Search every listed company")
def companies(session: SessionDep, me: Me, market: Market = "india",
              q: Annotated[str, Query(max_length=64)] = "",
              sort: Literal["name", "change", "fall", "turnover"] = "turnover",
              page: Annotated[int, Query(ge=1, le=1000)] = 1,
              size: Annotated[int, Query(ge=1, le=100)] = 25) -> dict:
    allow(market, me)
    latest = service.latest_session(session, market)
    change = (MarketBar.close / func.nullif(MarketBar.prev_close, 0) - 1) * 100
    turnover = MarketBar.close * func.coalesce(MarketBar.volume, 0)
    stmt = (select(ListedCompany, MarketBar, change.label("change"), turnover.label("turnover"))
            .outerjoin(MarketBar, (MarketBar.company_id == ListedCompany.id) & (MarketBar.session_date == latest))
            .where(ListedCompany.market == market, ListedCompany.is_active))
    if text := q.strip():
        stmt = stmt.where(or_(ListedCompany.symbol.icontains(text, autoescape=True),
                              ListedCompany.name.icontains(text, autoescape=True)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    order = {"name": [ListedCompany.symbol], "change": [change.desc().nullslast()], "fall": [change.asc().nullslast()],
             "turnover": [turnover.desc().nullslast()]}[sort]
    if text:  # an exact ticker, then tickers that start with the text, come first
        order = [(func.upper(ListedCompany.symbol) != text.upper()), ~ListedCompany.symbol.istartswith(text, autoescape=True), *order]
    rows = session.execute(stmt.order_by(*order, ListedCompany.symbol).limit(size).offset((page - 1) * size)).all()
    names = _instrument_names()
    # A company the models already follow keeps its richer page.
    followed = {("india", s[:-3]) if s.endswith(".NS") else ("usa", s): s for s in session.scalars(select(Instrument.symbol))}
    items = []
    for c, bar, chg, turn in rows:
        inst = followed.get((c.market, c.symbol))
        items.append({"symbol": inst or company_key(c), "ticker": c.symbol,
                      "name": display_name(inst) if inst else c.name or names.get((c.market, c.symbol)) or c.symbol,
                      "segment": c.segment, "market": c.market, "currency": CURRENCY[c.market],
                      "price": bar.close if bar else None, "change_pct": chg, "volume": bar.volume if bar else None,
                      "turnover": turn})
    return {"items": items, "total": total, "page": page, "size": size, "session_date": latest}


@router.get("/company", summary="One company: prices and plain facts (loads a year of prices the first time)")
def company(session: SessionDep, me: Me, key: Annotated[str, Query(max_length=40, pattern=r"^(IN|US):[A-Z0-9&.\-]+$")]) -> dict:
    c = find_company(session, key, me)
    if c is None:
        raise ApiError(404, "unknown_company", "That company isn't in the list.")
    note = service.load_history(session, c)
    bars = session.execute(select(MarketBar).where(MarketBar.company_id == c.id).order_by(MarketBar.session_date)).scalars().all()
    closes = service.adjusted_closes([(b.session_date, b.close) for b in bars], c.actions, c.market == "india")
    return {"company": company_summary(session, c), "note": note, "active": c.is_active,
            "source": "NSE" if c.market == "india" else "Massive",
            "actions": [a for a in c.actions if a["factor"] != 1.0 or a["type"] == "DIVIDEND"],
            "bars": [{"session_date": b.session_date, "close": x} for b, x in zip(bars, closes)]}


# ---- admin ----------------------------------------------------------------------------------

@router.get("/status", summary="Daily fetch status", dependencies=[Depends(require_admin)])
def status(session: SessionDep) -> dict:
    now, out = service._now(), []
    for m in service.MARKETS:
        runs = session.scalars(select(MarketFetch).where(MarketFetch.market == m).order_by(MarketFetch.id.desc()).limit(8)).all()
        out.append({
            "market": m, "configured": service.configured(m), "latest_session": service.latest_session(session, m),
            "expected_session": service.expected_session(m, service.last_open(now)),
            "companies": session.scalar(select(func.count()).select_from(ListedCompany).where(
                ListedCompany.market == m, ListedCompany.is_active)),
            "named": session.scalar(select(func.count()).select_from(ListedCompany).where(
                ListedCompany.market == m, ListedCompany.is_active, ListedCompany.name.is_not(None))),
            "runs": [{"id": r.id, "status": r.status, "requested_by": r.requested_by, "created_at": r.created_at,
                      "finished_at": r.finished_at, "session_date": r.session_date, "listed": r.listed, "received": r.received,
                      "inserted": r.inserted, "updated": r.updated, "message": r.message} for r in runs]})
    return {"markets": out, "next_run": service.next_open(now)}


class FetchIn(BaseModel):
    market: Market


@router.post("/fetch", status_code=202, summary="Ask the worker to fetch now", dependencies=[Depends(require_admin)])
def fetch_now(session: SessionDep, body: FetchIn) -> dict:
    if not service.configured(body.market):
        raise ApiError(409, "not_configured", "Add MASSIVE_API_KEY to .env and restart to fetch US data.")
    open_run = session.scalar(select(MarketFetch.id).where(MarketFetch.market == body.market,
                                                           MarketFetch.status.in_(("queued", "running"))))
    if open_run:
        raise ApiError(409, "already_running", "A fetch for this market is already waiting or running.")
    f = MarketFetch(market=body.market, status="queued", requested_by="admin")
    session.add(f)
    session.commit()
    return {"id": f.id, "status": "queued"}
