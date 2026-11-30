"""Where whole-market data comes from. Everything returned here is untrusted and is validated.

India: NSE's official public MCP servers (https://www.nseindia.com/nse-mcp). Free, no key. For
information and learning, not commercial use, and not for training AI systems.

USA: Massive (formerly Polygon.io) grouped daily bars with the owner's own MASSIVE_API_KEY, plus
Nasdaq Trader's symbol directory for names. Massive's individual terms don't allow showing the
data to other people, so the API serves it to admins only.
"""

from __future__ import annotations

import json
import math
import os
import re
import string
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests

NSE_EOD = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
NSE_LIVE = "https://mcp.nseindia.in/cmmkt/mcp"
MASSIVE = "https://api.massive.com"
NASDAQ_DIR = "https://www.nasdaqtrader.com/dynamic/SymDir/"
# Fund reference values ("...INAV") and temporary rights ("...-RE") are on NSE's list but aren't companies.
NOT_A_COMPANY = re.compile(r"INAV$|-RE\d*$")
FUND = re.compile(r"ETF|BEES|LIQUID")
MAX_ACTION_CHECKS = 80
SYMBOL = re.compile(r"^[A-Z0-9&.\-]{1,32}$")


class SourceError(Exception):
    """The source can't be used right now. The message is safe to show to an admin."""


@dataclass(frozen=True)
class Listing:
    symbol: str
    segment: str  # main | sme | fund
    name: str | None = None


@dataclass(frozen=True)
class Quote:
    symbol: str
    session: date
    open: float | None
    high: float | None
    low: float | None
    close: float
    prev_close: float | None
    volume: int | None


@dataclass
class Day:
    """One market, one session, as the source reported it."""

    market: str
    session: date
    listings: list[Listing]
    quotes: list[Quote]
    source: str
    rejected: list[str] = field(default_factory=list)  # symbols with impossible prices
    unanswered: list[str] = field(default_factory=list)  # listed, but the source had no quote
    not_traded: int = 0  # latest quote is from an earlier session
    stated_listed: int | None = None  # the source's own count, for cross-checking
    stated_up: int | None = None
    actions: dict[str, dict] = field(default_factory=dict)  # splits and bonuses effective on this day
    stated_down: int | None = None


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0:
        return None
    return float(v)


def make_quote(symbol: str, session: date, o: Any, h: Any, lo: Any, c: Any, prev: Any, vol: Any) -> Quote | None:
    """A valid quote, or None when the prices are impossible."""
    o, h, lo, c = _num(o), _num(h), _num(lo), _num(c)
    if c is None:
        return None
    if None not in (h, lo) and (h < lo or not lo - 1e-6 <= c <= h + 1e-6 or (o and not lo - 1e-6 <= o <= h + 1e-6)):
        return None
    try:
        v = int(vol) if vol is not None and math.isfinite(vol) and vol >= 0 else None
    except (TypeError, ValueError):
        v = None
    return Quote(symbol, session, o, h, lo, c, _num(prev), v)


# ---- India ----------------------------------------------------------------------------------

class McpClient:
    """Small MCP client (Streamable HTTP) that calls only the read tools named in this file."""

    def __init__(self, url: str, pause: float = 0.25):
        self.url, self.pause, self._id = url, pause, 0
        self.http = requests.Session()
        self.http.headers.update({"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                                  "User-Agent": "mcp-client/1.0"})
        self._ready = False

    def _post(self, method: str, params: dict | None = None, notify: bool = False) -> dict:
        self._id += 1
        body: dict = {"jsonrpc": "2.0", "method": method}
        if not notify:
            body["id"] = self._id
        if params is not None:
            body["params"] = params
        for attempt in range(3):
            try:
                r = self.http.post(self.url, json=body, timeout=30)
            except requests.RequestException as exc:
                if attempt == 2:
                    raise SourceError(f"NSE is not reachable ({type(exc).__name__}).") from exc
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == 2:
                    raise SourceError(f"NSE answered HTTP {r.status_code}.")
                time.sleep(5 * (attempt + 1))
                continue
            break
        if r.status_code >= 400:
            raise SourceError(f"NSE answered HTTP {r.status_code}.")
        if sid := r.headers.get("mcp-session-id"):
            self.http.headers["Mcp-Session-Id"] = sid
        if notify or not r.text:
            return {}
        try:
            if "text/event-stream" in r.headers.get("content-type", ""):
                r.encoding = "utf-8"
                frames = [json.loads(x[5:]) for x in r.text.splitlines() if x.startswith("data:")]
                msg = next(f for f in frames if "result" in f or "error" in f)
            else:
                msg = r.json()
        except (ValueError, StopIteration) as exc:
            raise SourceError("NSE sent an answer that could not be read.") from exc
        if "error" in msg:
            raise SourceError("NSE refused the request.")
        return msg["result"]

    def call(self, tool: str, **args: Any) -> dict:
        if not self._ready:
            self._post("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "mcp-client", "version": "1.0"}})
            self.http.headers["MCP-Protocol-Version"] = "2025-06-18"
            self._post("notifications/initialized", notify=True)
            self._ready = True
        time.sleep(self.pause)  # a free public service: stay gentle
        res = self._post("tools/call", {"name": tool, "arguments": args})
        try:
            if res.get("isError"):
                raise SourceError(f"NSE could not answer {tool}.")
            out = json.loads(res["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise SourceError(f"NSE's answer to {tool} could not be read.") from exc
        if not isinstance(out, dict):
            raise SourceError(f"NSE's answer to {tool} had an unexpected shape.")
        return out


class NseSource:
    market = "india"

    def __init__(self, eod: McpClient | None = None, live: McpClient | None = None):
        self.eod, self.live = eod or McpClient(NSE_EOD), live or McpClient(NSE_LIVE)

    def _prefix(self, tool: str, prefix: str) -> list[dict]:
        rows = self.live.call(tool, limit=500, symbolFilter=prefix).get("stocks", [])
        if len(rows) < 500 or len(prefix) > 2:
            return rows
        out: list[dict] = []  # at the cap: split into longer prefixes
        for ch in string.ascii_uppercase + string.digits + "&-":
            out += self._prefix(tool, prefix + ch)
        return out

    def listings(self) -> tuple[list[Listing], int | None]:
        found: dict[str, Listing] = {}
        raw: set[str] = set()
        for tool, segment in (("cm_get_equity_stocks", "main"), ("cm_get_sme_stocks", "sme")):
            for ch in string.ascii_uppercase + string.digits:
                for row in self._prefix(tool, ch):
                    sym = str(row.get("symbol", "")).strip().upper()
                    if SYMBOL.match(sym):
                        raw.add(sym)
                        if not NOT_A_COMPANY.search(sym):
                            found.setdefault(sym, Listing(sym, "fund" if FUND.search(sym) else segment))
        counts = self.live.call("cm_get_allstocks_status").get("segmentCounts") or {}
        stated = sum(int(counts.get(k) or 0) for k in ("EQUITY", "SME")) or None
        # Take the left-out codes off the exchange's own count too, so the two stay comparable.
        return list(found.values()), stated - (len(raw) - len(found)) if stated else None

    def latest_day(self, today: date, known: date | None) -> Day | None:
        """The latest finished session, or None when `known` is already the latest."""
        breadth = self.eod.call("get_market_breadth", date=today.isoformat())
        session = date.fromisoformat(str(breadth["date"]))
        if known is not None and session <= known:
            return None
        listings, stated = self.listings()
        day = Day("india", session, listings, [], "nse_mcp", stated_listed=stated,
                  stated_up=breadth.get("advances"), stated_down=breadth.get("declines"))
        symbols = [x.symbol for x in listings]
        for i in range(0, len(symbols), 50):
            batch = symbols[i:i + 50]
            answered = set()
            for q in self.eod.call("get_bulk_quote", symbols=batch).get("quotes", []):
                sym = str(q.get("symbol", ""))
                if sym not in batch or "error" in q or sym in answered:
                    continue
                answered.add(sym)
                try:
                    when = date.fromisoformat(str(q.get("date")))
                except ValueError:
                    day.rejected.append(sym)
                    continue
                if when != session:
                    day.not_traded += 1
                    continue
                quote = make_quote(sym, when, q.get("open"), q.get("high"), q.get("low"), q.get("close"),
                                   q.get("prev_close"), q.get("volume"))
                day.quotes.append(quote) if quote else day.rejected.append(sym)
            day.unanswered += [s for s in batch if s not in answered]
        self._adjust_for_splits(day)
        return day

    def _actions(self, symbol: str, start: date, end: date) -> list[dict]:
        acts = []
        raw = self.eod.call("get_corporate_actions", symbol=symbol, fromDate=start.isoformat(), toDate=end.isoformat())
        for a in raw.get("actions", []):
            factor = _num(a.get("adjustmentFactor"))
            try:
                ex = date.fromisoformat(str(a.get("exDate")))
            except ValueError:
                continue
            acts.append({"date": ex.isoformat(), "type": str(a.get("actionType", ""))[:32],
                         "text": str(a.get("purpose", ""))[:200], "factor": factor or 1.0})
        return acts

    def _adjust_for_splits(self, day: Day) -> None:
        """NSE's previous close is not adjusted on split and bonus days, which looks like a crash. Check sharp movers."""
        def change(q: Quote) -> float:
            return (q.close / q.prev_close - 1) * 100 if q.prev_close else 0.0

        sharp = sorted((q for q in day.quotes if change(q) <= -6 or change(q) > 20.5), key=lambda q: -abs(change(q)))
        fixed: dict[str, Quote] = {}
        for q in sharp[:MAX_ACTION_CHECKS]:
            try:
                acts = self._actions(q.symbol, day.session, day.session)
            except SourceError:
                continue  # the review still lists it as a very large move
            for a in acts:
                if a["factor"] != 1.0 and a["date"] == day.session.isoformat():
                    day.actions[q.symbol] = a
                    prev = (fixed.get(q.symbol) or q).prev_close
                    fixed[q.symbol] = Quote(**{**q.__dict__, "prev_close": prev * a["factor"]})
        day.quotes = [fixed.get(q.symbol, q) for q in day.quotes]

    def history(self, symbol: str, today: date) -> tuple[list[Quote], list[dict]]:
        """About one year of bars, plus splits and bonuses (NSE prices are not adjusted for them)."""
        quotes: dict[date, Quote] = {}
        end, oldest = "today", today - timedelta(days=366)
        for _ in range(5):
            chunk = self.eod.call("get_stock_history", symbol=symbol, months=3, endDate=end)
            for r in chunk.get("data", []):
                try:
                    d = date.fromisoformat(str(r.get("date")))
                except ValueError:
                    continue
                q = make_quote(symbol, d, r.get("open"), r.get("high"), r.get("low"), r.get("close"),
                               r.get("prevClose"), r.get("volume"))
                if q and d >= oldest:
                    quotes[d] = q
            try:
                first = date.fromisoformat(str(chunk.get("from_date")))
            except ValueError:
                break
            if first <= oldest:
                break
            end = (first - timedelta(days=1)).isoformat()
        return sorted(quotes.values(), key=lambda q: q.session), self._actions(symbol, oldest, today)


# ---- USA ------------------------------------------------------------------------------------

class UsSource:
    market = "usa"

    def __init__(self, key: str | None = None, http: requests.Session | None = None):
        self.key = (key if key is not None else os.environ.get("MASSIVE_API_KEY", "")).strip()
        self.http = http or requests.Session()

    @property
    def configured(self) -> bool:
        return bool(self.key)

    def _get(self, path: str) -> dict:
        if not self.key:
            raise SourceError("Add MASSIVE_API_KEY to .env to fetch US data.")
        try:
            r = self.http.get(MASSIVE + path, headers={"Authorization": f"Bearer {self.key}"}, timeout=60)
        except requests.RequestException as exc:
            raise SourceError(f"Massive is not reachable ({type(exc).__name__}).") from exc
        if r.status_code == 401:
            raise SourceError("Massive rejected the API key. Check MASSIVE_API_KEY.")
        if r.status_code == 403:
            return {}  # that day isn't released to this plan yet
        if r.status_code == 429:
            raise SourceError("Massive's limit of 5 requests a minute was reached. Try again shortly.")
        if r.status_code >= 400:
            raise SourceError(f"Massive answered HTTP {r.status_code}.")
        try:
            return r.json()
        except ValueError as exc:
            raise SourceError("Massive sent an answer that could not be read.") from exc

    def listings(self) -> list[Listing]:
        out: dict[str, Listing] = {}
        for name, sym_col, etf_col, test_col in (("nasdaqlisted.txt", 0, 6, 3), ("otherlisted.txt", 0, 4, 6)):
            try:
                r = self.http.get(NASDAQ_DIR + name, timeout=60)
                r.raise_for_status()
            except requests.RequestException as exc:
                raise SourceError(f"The US symbol list is not reachable ({type(exc).__name__}).") from exc
            for line in r.text.splitlines()[1:]:
                p = line.split("|")
                if len(p) < 7 or line.startswith("File Creation Time") or p[test_col] == "Y":
                    continue
                if SYMBOL.match(p[sym_col]):
                    out[p[sym_col]] = Listing(p[sym_col], "fund" if p[etf_col] == "Y" else "main", p[1].strip()[:256])
        return list(out.values())

    def _grouped(self, d: date) -> list[dict]:
        return self._get(f"/v2/aggs/grouped/locale/us/market/stocks/{d}?adjusted=true").get("results") or []

    def latest_day(self, today: date, known: date | None) -> Day | None:
        d = today - timedelta(days=1)
        for _ in range(4):  # weekends and holidays; stays inside 5 requests a minute
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            if known is not None and d <= known:
                return None
            rows = self._grouped(d)
            if rows:
                break
            d -= timedelta(days=1)
        else:
            raise SourceError("Massive returned no US data for the last few days.")
        listed = {x.symbol: x for x in self.listings()}
        day = Day("usa", d, list(listed.values()), [], "massive")
        seen = set()
        for r in rows:
            sym = str(r.get("T", ""))
            if sym not in listed or sym in seen:
                continue
            seen.add(sym)
            q = make_quote(sym, d, r.get("o"), r.get("h"), r.get("l"), r.get("c"), None, r.get("v"))
            day.quotes.append(q) if q else day.rejected.append(sym)
        day.not_traded = len(listed) - len(seen)
        return day

    def history(self, symbol: str, today: date) -> tuple[list[Quote], list[dict]]:
        start = today - timedelta(days=366)
        rows = self._get(f"/v2/aggs/ticker/{symbol}/range/1/day/{start}/{today - timedelta(days=1)}"
                         "?adjusted=true&sort=asc&limit=5000").get("results") or []
        out, prev = [], None
        for r in rows:
            try:
                d = datetime.fromtimestamp(r["t"] / 1000, timezone.utc).astimezone(ZoneInfo("America/New_York")).date()
            except (KeyError, TypeError, ValueError, OSError):
                continue
            q = make_quote(symbol, d, r.get("o"), r.get("h"), r.get("l"), r.get("c"), prev, r.get("v"))
            if q:
                out.append(q)
                prev = q.close
        return out, []


def make_source(market: str) -> NseSource | UsSource:
    return NseSource() if market == "india" else UsSource()
