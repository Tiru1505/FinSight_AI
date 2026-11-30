"""Fetch, store, review and schedule whole-market data."""

from __future__ import annotations

import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from finsight.db.models import ListedCompany, MarketBar, MarketFetch, MarketReview
from finsight.market.review import build_review
from finsight.market.sources import Day, Quote, SourceError, UsSource, make_source

log = logging.getLogger("finsight.market")
MARKETS = ("india", "usa")
TZ = {"india": ZoneInfo("Asia/Kolkata"), "usa": ZoneInfo("America/New_York")}
INDIA_READY = (19, 0)  # NSE closes 15:30 IST and publishes final numbers in the evening
US_READY = (0, 30)  # Massive's free plan releases a day after midnight New York time
# Both markets are fetched at each of these moments, Monday to Friday, in that market's own time.
OPENS = {"india": (9, 15), "usa": (9, 30)}
RETRY = timedelta(minutes=60)
MAX_TRIES = 4  # per opening, when the source answers but has nothing newer or the data looks bad
LOCK_KEY = {"india": 730_001, "usa": 730_002}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def configured(market: str) -> bool:
    return market == "india" or UsSource().configured


def expected_session(market: str, now: datetime) -> date:
    """The newest session that should be available. Weekends are skipped; a holiday simply gives 'no new data'."""
    local = now.astimezone(TZ[market])
    h, m = INDIA_READY if market == "india" else US_READY
    ready = (local.hour, local.minute) >= (h, m)
    d = local.date() - timedelta(days=(0 if ready else 1) + (1 if market == "usa" else 0))
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def _opens(market: str, now: datetime):
    """This market's weekday opening moments around `now`, oldest first. Daylight saving is handled by the zone."""
    tz, (h, m) = TZ[market], OPENS[market]
    today = now.astimezone(tz).date()
    for k in range(-5, 6):
        d = today + timedelta(days=k)
        if d.weekday() < 5:
            yield datetime(d.year, d.month, d.day, h, m, tzinfo=tz).astimezone(timezone.utc)


def last_open(now: datetime) -> datetime:
    return max(t for mk in MARKETS for t in _opens(mk, now) if t <= now)


def next_open(now: datetime) -> datetime:
    return min(t for mk in MARKETS for t in _opens(mk, now) if t > now)


def latest_session(session: Session, market: str) -> date | None:
    return session.scalar(select(func.max(MarketReview.session_date)).where(MarketReview.market == market))


def plan(session: Session, market: str, now: datetime) -> str | None:
    """What the scheduler should do now: "first" (the opening's run), "retry", or None."""
    slot = last_open(now)
    runs = session.scalars(select(MarketFetch).where(MarketFetch.market == market, MarketFetch.created_at >= slot)
                           .order_by(MarketFetch.id)).all()
    if not runs:
        return "first"
    last = runs[-1]
    if last.status in ("queued", "running") or now - (last.finished_at or last.created_at) < RETRY:
        return None
    if last.status == "failed":
        return "retry"
    if len(runs) >= MAX_TRIES or not configured(market):
        return None
    latest = latest_session(session, market)
    # Measured at the opening itself, so nothing is fetched between two openings just because a new day was published.
    if latest is None or latest < expected_session(market, slot):
        return "retry"
    verdict = session.scalar(select(MarketReview.verdict).where(MarketReview.market == market,
                                                                MarketReview.session_date == latest))
    return "retry" if verdict == "bad" else None


def save_quotes(session: Session, ids: dict[str, int], quotes: list[Quote], source: str) -> tuple[int, int]:
    """Insert new bars and correct changed ones. Returns (inserted, updated)."""
    inserted = updated = 0
    rows = [{"company_id": ids[q.symbol], "session_date": q.session, "open": q.open, "high": q.high, "low": q.low,
             "close": q.close, "prev_close": q.prev_close, "volume": q.volume, "source": source} for q in quotes]
    cols = ("open", "high", "low", "close", "prev_close", "volume")
    for i in range(0, len(rows), 1000):
        stmt = insert(MarketBar).values(rows[i:i + 1000])
        new = stmt.excluded
        # coalesce: a later, thinner answer must not erase a value we already have
        stmt = stmt.on_conflict_do_update(
            index_elements=["company_id", "session_date"],
            set_={**{c: func.coalesce(getattr(new, c), getattr(MarketBar, c)) for c in cols}, "source": new.source,
                  "fetched_at": func.now()},
            where=text(" OR ".join(f"(excluded.{c} IS NOT NULL AND excluded.{c} IS DISTINCT FROM market_bars.{c})" for c in cols)),
        ).returning(text("(xmax = 0) AS fresh"))
        res = [r[0] for r in session.execute(stmt)]
        inserted += sum(res)
        updated += len(res) - sum(res)
    return inserted, updated


def store_day(session: Session, day: Day) -> tuple[int, int]:
    if day.listings:
        rows = [{"market": day.market, "symbol": x.symbol, "name": x.name, "segment": x.segment, "is_active": True,
                 "first_seen": day.session, "last_seen": day.session} for x in day.listings]
        for i in range(0, len(rows), 1000):
            stmt = insert(ListedCompany).values(rows[i:i + 1000])
            session.execute(stmt.on_conflict_do_update(
                constraint="uq_listed_companies_market_symbol",
                set_={"name": func.coalesce(stmt.excluded.name, ListedCompany.name), "segment": stmt.excluded.segment,
                      "is_active": True, "last_seen": func.greatest(ListedCompany.last_seen, stmt.excluded.last_seen)}))
        stated_ok = not day.stated_listed or len(day.listings) >= .95 * day.stated_listed
        if stated_ok:  # a short list must not mark real companies as delisted
            session.execute(update(ListedCompany).where(ListedCompany.market == day.market, ListedCompany.last_seen < day.session)
                            .values(is_active=False))
    ids = dict(session.execute(select(ListedCompany.symbol, ListedCompany.id).where(ListedCompany.market == day.market)).all())
    if day.market == "usa" and any(q.prev_close is None for q in day.quotes):
        # The US feed has no previous close, so use our own last stored one.
        prev_day = session.scalar(select(func.max(MarketBar.session_date)).join(ListedCompany).where(
            ListedCompany.market == "usa", MarketBar.session_date < day.session, MarketBar.source == day.source))
        prev = dict(session.execute(select(ListedCompany.symbol, MarketBar.close).join(MarketBar).where(
            ListedCompany.market == "usa", MarketBar.session_date == prev_day)).all()) if prev_day else {}
        day.quotes = [Quote(**{**q.__dict__, "prev_close": prev.get(q.symbol)}) for q in day.quotes]
    for sym, act in day.actions.items():  # keeps charts right when the company's history was loaded earlier
        c = session.get(ListedCompany, ids[sym])
        if act not in c.actions:
            c.actions = [*c.actions, act]
    return save_quotes(session, ids, day.quotes, day.source)


def _finish(factory: sessionmaker, fetch_id: int, **values) -> None:
    with factory.begin() as s:
        s.execute(update(MarketFetch).where(MarketFetch.id == fetch_id).values(finished_at=_now(), **values))


def run_fetch(factory: sessionmaker, market: str, source=None, fetch_id: int | None = None,
              requested_by: str = "schedule", now: datetime | None = None, refresh: bool = False) -> int:
    """Fetch, store and review the latest session. Never raises for source problems; the result is recorded.

    With `refresh`, a session that is already stored is fetched again, which picks up the exchange's corrections.
    """
    source, now = source or make_source(market), now or _now()
    with factory.begin() as s:
        if fetch_id is None:
            f = MarketFetch(market=market, status="running", requested_by=requested_by, created_at=now)
            s.add(f)
            s.flush()
            fetch_id = f.id
        else:
            s.execute(update(MarketFetch).where(MarketFetch.id == fetch_id).values(status="running"))
    engine = factory.kw["bind"]
    with engine.connect() as lock:  # one fetch per market at a time, across processes
        if not lock.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY[market]}).scalar():
            _finish(factory, fetch_id, status="failed", message="Another fetch for this market is already running.")
            return fetch_id
        try:
            with factory() as s:
                known = None if refresh else latest_session(s, market)
                if known and s.scalar(select(MarketReview.verdict).where(
                        MarketReview.market == market, MarketReview.session_date == known)) == "bad":
                    known -= timedelta(days=1)
            today = now.astimezone(TZ[market]).date()
            day = source.latest_day(today, known)
            if day is None:
                _finish(factory, fetch_id, status="no_new_data", session_date=known,
                        message="The newest session is already stored (a weekend or holiday, or not published yet).")
                return fetch_id
            if not day.quotes:
                raise SourceError("The source returned no prices.")
            with factory.begin() as s:
                ins, upd = store_day(s, day)
                s.flush()
                report = build_review(s, day)
                stmt = insert(MarketReview).values(market=market, session_date=day.session, verdict=report["verdict"], report=report)
                s.execute(stmt.on_conflict_do_update(index_elements=["market", "session_date"],
                                                     set_={"verdict": stmt.excluded.verdict, "report": stmt.excluded.report,
                                                           "created_at": func.now()}))
            _finish(factory, fetch_id, status="succeeded", session_date=day.session, listed=len(day.listings),
                    received=len(day.quotes), inserted=ins, updated=upd, message=report["sentence"][:1000])
            log.info("%s %s: %d prices, review %s", market, day.session, len(day.quotes), report["verdict"])
        except SourceError as exc:
            log.warning("%s fetch failed: %s", market, exc)
            _finish(factory, fetch_id, status="failed", message=str(exc)[:1000])
        except Exception as exc:
            log.exception("%s fetch crashed", market)
            _finish(factory, fetch_id, status="failed", message=f"Unexpected problem ({type(exc).__name__}). See the worker log.")
        finally:
            lock.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY[market]})
    return fetch_id


# ---- history on demand ----------------------------------------------------------------------

MAX_LOADS_PER_HOUR = 60
_loads: list[float] = []
_load_lock = threading.Lock()


def load_history(session: Session, company: ListedCompany, source=None) -> str | None:
    """Load about a year of bars the first time a company is opened. Returns a note if it couldn't."""
    if company.history_loaded_at is not None:
        return None
    with _load_lock:  # one at a time, so the source sees a gentle trickle
        session.refresh(company)
        if company.history_loaded_at is not None:
            return None
        cutoff = time.monotonic() - 3600
        _loads[:] = [t for t in _loads if t > cutoff]
        if len(_loads) >= MAX_LOADS_PER_HOUR:
            return "Past prices are being limited right now. Try again in an hour."
        _loads.append(time.monotonic())
        src = source or make_source(company.market)
        try:
            quotes, actions = src.history(company.symbol, _now().astimezone(TZ[company.market]).date())
        except SourceError as exc:
            log.warning("history %s %s: %s", company.market, company.symbol, exc)
            return "Past prices couldn't be loaded right now."
        except Exception:
            log.exception("history %s %s", company.market, company.symbol)
            return "Past prices couldn't be loaded right now."
        # Days the daily fetch already reviewed stay as they are (their previous close may be split-adjusted).
        have = set(session.scalars(select(MarketBar.session_date).where(MarketBar.company_id == company.id)))
        save_quotes(session, {company.symbol: company.id}, [q for q in quotes if q.session not in have],
                    f"{src.market}_history")
        company.actions = actions
        company.history_loaded_at = _now()
        session.commit()
    return None


def adjusted_closes(bars: list[tuple[date, float]], actions: list[dict], adjust: bool) -> list[float]:
    """Closes made comparable across splits and bonuses."""
    if not adjust:
        return [c for _, c in bars]
    out = []
    for d, c in bars:
        for a in actions:
            if a["factor"] != 1.0 and d < date.fromisoformat(a["date"]):
                c *= a["factor"]
        out.append(c)
    return out


# ---- schedule -------------------------------------------------------------------------------

def last_finished_day(market: str, now: datetime) -> date:
    """The newest local date whose trading is over (both exchanges have closed and settled by 16:30 local time)."""
    local = now.astimezone(TZ[market])
    return local.date() - timedelta(days=0 if (local.hour, local.minute) >= (16, 30) else 1)


def update_yahoo(market: str, now: datetime | None = None) -> None:
    """Bring the model stocks up to date too (full history, so adjusted prices stay consistent)."""
    from finsight.data.download_yfinance import main as download
    from finsight.data.symbols import STARTER_UNIVERSE
    from finsight.db.import_cli import main as do_import

    symbols = [i.symbol for i in STARTER_UNIVERSE if i.market == market]
    # Finished days only: at an opening, Yahoo already shows a half-made bar for today.
    end = last_finished_day(market, now or _now())
    got = download(["--symbols", *symbols, "--start", "2005-01-01", "--end", end.isoformat()])
    if do_import(["--symbols", *symbols]) or got:
        raise RuntimeError("some symbols could not be refreshed")


def tick(factory: sessionmaker, now: datetime | None = None, run=run_fetch, yahoo=update_yahoo) -> list[str]:
    """One scheduler pass: queued requests first, then whatever is due. Returns the markets fetched."""
    now, done = now or _now(), []
    for market in MARKETS:
        with factory.begin() as s:
            s.execute(update(MarketFetch).where(MarketFetch.market == market, MarketFetch.status == "running",
                                                MarketFetch.created_at < now - timedelta(hours=2))
                      .values(status="failed", finished_at=now, message="The worker stopped while this was running."))
            job = s.scalars(select(MarketFetch).where(MarketFetch.market == market, MarketFetch.status == "queued")
                            .order_by(MarketFetch.id).limit(1).with_for_update(skip_locked=True)).first()
            fetch_id = job.id if job else None
            if job:
                job.status = "running"
            todo = "first" if job else plan(s, market, now)
        if not todo:
            continue
        ok = True
        if yahoo:
            try:  # first, so the review can compare the two sources
                yahoo(market)
            except Exception:
                ok = False
                log.exception("Yahoo update for %s failed", market)
        if not configured(market):
            with factory.begin() as s:
                s.add(MarketFetch(market=market, requested_by="schedule", status="succeeded" if ok else "failed",
                                  created_at=now, finished_at=now,
                                  session_date=expected_session(market, now) if ok else None,
                                  message="Refreshed the model stocks only. The whole-market feed isn't set up." if ok
                                  else "The model stocks couldn't be refreshed."))
            done.append(market)
            continue
        run(factory, market, fetch_id=fetch_id, now=now, refresh=todo == "first")
        done.append(market)
    return done


def run_forever(factory: sessionmaker, stop: threading.Event | None = None, every: float = 20.0) -> None:
    stop = stop or threading.Event()
    log.info("market scheduler started")
    while not stop.is_set():
        try:
            tick(factory)
        except Exception:
            log.exception("market scheduler pass failed")
        stop.wait(every)
