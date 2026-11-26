"""Starter instrument universe for FinSight AI.

Each instrument records the market metadata we need to interpret daily bars
correctly. Daily bars are exchange-local *session dates*; India and US sessions
are never aligned by pretending their calendars or closes match.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Market = Literal["india", "usa"]
Kind = Literal["equity", "index"]


@dataclass(frozen=True)
class Instrument:
    symbol: str  # provider symbol, e.g. "RELIANCE.NS" or "^GSPC"
    market: Market  # selects data/raw/<market>/
    exchange: str
    currency: str
    timezone: str  # IANA zone used to derive the session date
    kind: Kind
    session_close: str = "16:00"  # regular close, exchange-local HH:MM

    @property
    def safe_name(self) -> str:
        """Filesystem-safe name: '^NSEI' -> 'IDX_NSEI', 'RELIANCE.NS' -> 'RELIANCE_NS'."""
        name = self.symbol
        if name.startswith("^"):
            name = "IDX_" + name[1:]
        return name.replace(".", "_").replace("/", "_")


_IN = dict(market="india", exchange="NSE", currency="INR", timezone="Asia/Kolkata",
           session_close="15:30")
_US_TZ = "America/New_York"

STARTER_UNIVERSE: tuple[Instrument, ...] = (
    Instrument("RELIANCE.NS", kind="equity", **_IN),
    Instrument("TCS.NS", kind="equity", **_IN),
    Instrument("INFY.NS", kind="equity", **_IN),
    Instrument("^NSEI", kind="index", **_IN),
    Instrument("AAPL", "usa", "NASDAQ", "USD", _US_TZ, "equity"),
    Instrument("MSFT", "usa", "NASDAQ", "USD", _US_TZ, "equity"),
    Instrument("NVDA", "usa", "NASDAQ", "USD", _US_TZ, "equity"),
    Instrument("^GSPC", "usa", "SNP", "USD", _US_TZ, "index"),
)

_BY_SYMBOL = {i.symbol.upper(): i for i in STARTER_UNIVERSE}


def get_instrument(symbol: str) -> Instrument:
    try:
        return _BY_SYMBOL[symbol.upper()]
    except KeyError:
        allowed = ", ".join(i.symbol for i in STARTER_UNIVERSE)
        raise ValueError(f"Unknown symbol {symbol!r}. Configured symbols: {allowed}") from None
