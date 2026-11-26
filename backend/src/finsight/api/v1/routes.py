from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from finsight.api.deps import get_session, require_api_key
from finsight.api.v1.schemas import (Bar, Coverage, Freshness, InstrumentList, InstrumentOut,
                                     MarketData, Page, SnapshotRef)
from finsight.core.errors import ApiError
from finsight.db import queries

router = APIRouter(prefix="/api/v1", tags=["v1"], dependencies=[Depends(require_api_key)])
SessionDep = Annotated[Session, Depends(get_session)]

MAX_LIMIT = 5000
PRICE_VIEWS = {
    "raw": "open/high/low/close as Yahoo reports them with auto_adjust=False: split-adjusted "
           "retroactively, not dividend-adjusted. These are not as-traded historical prices.",
    "adjusted": "adj_close is the provider's split- and dividend-adjusted close. "
                "Use for returns and forecasting targets.",
}
CAVEATS = [
    "Source: Yahoo Finance via the unofficial yfinance library; research/educational use only.",
    "Yahoo history can be revised and is not point-in-time.",
    "session_date is the exchange-local trading date; India and US sessions are not aligned.",
    "Index volume from Yahoo is unreliable.",
]


def _staleness(last: date | None, tz: str) -> str | None:
    """Calendar days between the last stored session and today in the exchange's zone."""
    if last is None:
        return None
    days = (datetime.now(timezone.utc).astimezone(ZoneInfo(tz)).date() - last).days
    return f"{days} calendar day(s) since the last stored session" if days > 0 else "includes today"


def _instrument_out(inst, n, first, last, downloaded_at, provider) -> InstrumentOut:
    return InstrumentOut(
        symbol=inst.symbol, market=inst.market, exchange=inst.exchange, currency=inst.currency,
        timezone=inst.timezone, kind=inst.kind,
        coverage=Coverage(bar_count=n, first_session=first, last_session=last),
        freshness=Freshness(last_session=last, downloaded_at=downloaded_at, provider=provider,
                            sessions_behind_note=_staleness(last, inst.timezone)),
    )


@router.get("/instruments", response_model=InstrumentList, summary="Configured instruments with stored coverage")
def list_instruments(session: SessionDep, market: Literal["india", "usa"] | None = None) -> InstrumentList:
    rows = queries.instruments_with_coverage(session, market)
    return InstrumentList(items=[_instrument_out(*r) for r in rows])


@router.get("/market-data/{symbol}", response_model=MarketData, summary="Stored daily bars with provenance")
def market_data(
    session: SessionDep,
    symbol: Annotated[str, Path(min_length=1, max_length=32, pattern=r"^[\^A-Za-z0-9.\-]+$")],
    start: Annotated[date | None, Query(description="Inclusive session date")] = None,
    end: Annotated[date | None, Query(description="Inclusive session date")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 2000,
) -> MarketData:
    if start and end and start > end:
        raise ApiError(400, "invalid_range", "`start` must be on or before `end`.",
                       {"start": str(start), "end": str(end)})
    inst = queries.get_instrument(session, symbol)
    if inst is None:
        raise ApiError(404, "unknown_symbol", f"Symbol {symbol!r} is not configured.")

    match = [r for r in queries.instruments_with_coverage(session, inst.market) if r[0].id == inst.id]
    instrument = _instrument_out(*match[0])
    bars, has_more = queries.bars_page(session, inst.id, start, end, limit)
    snaps = queries.snapshots_by_id(session, {b.snapshot_id for b in bars})
    next_start = None
    if has_more and bars:
        next_start = date.fromordinal(bars[-1].session_date.toordinal() + 1)

    return MarketData(
        instrument=instrument,
        price_views=PRICE_VIEWS,
        requested={"start": start, "end": end},
        bars=[Bar.model_validate(b, from_attributes=True) for b in bars],
        snapshots=[SnapshotRef.model_validate(s, from_attributes=True) for s in snaps],
        page=Page(limit=limit, returned=len(bars), has_more=has_more, next_start=next_start),
        caveats=CAVEATS,
    )
