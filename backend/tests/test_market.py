"""Whole-market fetch, review, schedule and API. No network: sources are stand-ins."""

import json
import warnings
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, select, update

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from fastapi.testclient import TestClient

from finsight.api.app import create_app
from finsight.core.security import hash_password
from finsight.db.importer import ensure_instruments
from finsight.db.models import ListedCompany, MarketBar, MarketFetch, MarketReview, User
from finsight.market import service, sources
from finsight.market.service import adjusted_closes, expected_session, last_open, next_open, plan, run_fetch, tick
from finsight.market.sources import Day, Listing, McpClient, NseSource, Quote, SourceError, UsSource, make_quote
from test_db import db_url, session_factory  # noqa: F401

D1, D2 = date(2026, 11, 27), date(2026, 11, 30)
PW = "a long test only password"


# ---- sources --------------------------------------------------------------------------------

@pytest.mark.parametrize("o,h,lo,c", [(1, 2, 3, 2), (1, 2, 1, 5), (9, 2, 1, 2), (1, 2, 1, 0), (1, 2, 1, float("nan")), (1, 2, 1, "x"), (1, 2, 1, True)])
def test_impossible_prices_are_rejected(o, h, lo, c):
    assert make_quote("A", D2, o, h, lo, c, 1, 10) is None


def test_quote_keeps_missing_values_missing():
    q = make_quote("A", D2, None, 0, None, 10.0, 0, -5)
    assert q.close == 10 and q.open is None and q.high is None and q.prev_close is None and q.volume is None


class FakeMcp:
    def __init__(self, **tools):
        self.tools, self.calls = tools, []

    def call(self, tool, **args):
        self.calls.append(tool)
        v = self.tools[tool]
        return v(**args) if callable(v) else v


def nse(n=120, broken=(), missing=(), old=(), session=D2, stated=None, up=None):
    syms = [f"A{i:03d}" for i in range(n)]

    def stocks(limit, symbolFilter):
        return {"stocks": [{"symbol": s, "series": "EQ"} for s in syms if s.startswith(symbolFilter)][:limit]}

    def quotes(symbols):
        out = []
        for s in symbols:
            i = int(s[1:])
            if s in missing:
                out.append({"symbol": s, "error": "not found"})
                continue
            c = 100 + i
            out.append({"symbol": s, "open": c, "high": c + 2, "low": 999 if s in broken else c - 2, "close": c, "volume": 1_000_000,
                        "prev_close": c * (0.99 if i % 3 else 1.01), "date": str(D1 if s in old else session)})
        return {"quotes": out + [{"symbol": "NOTASKED", "close": 5, "date": str(session)}]}
    rising = sum(1 for i in range(n) if i % 3)
    return NseSource(FakeMcp(get_market_breadth={"date": str(session), "advances": rising if up is None else up, "declines": n - rising},
                             get_bulk_quote=quotes),
                     FakeMcp(cm_get_equity_stocks=stocks, cm_get_sme_stocks={"stocks": [{"symbol": "bad symbol!"}]},
                             cm_get_allstocks_status={"segmentCounts": {"EQUITY": stated or n, "SME": 0, "BONDS": 9}}))


def test_nse_day_is_complete_and_filters_bad_rows():
    day = nse(broken=["A005"], missing=["A006"], old=["A007"]).latest_day(D2, None)
    assert day.session == D2 and len(day.listings) == 120 and len(day.quotes) == 117
    assert day.rejected == ["A005"] and day.unanswered == ["A006"] and day.not_traded == 1
    assert "NOTASKED" not in {q.symbol for q in day.quotes}
    src = nse()
    assert src.latest_day(D2, D2) is None and "get_bulk_quote" not in src.eod.calls  # nothing new: no bulk download


def test_nse_listing_splits_prefixes_at_the_cap():
    syms = [f"A{a}{b:02d}" for a in "ABCDEFGHIJ" for b in range(60)]  # 600 symbols starting with A
    live = FakeMcp(cm_get_equity_stocks=lambda limit, symbolFilter: {"stocks": [{"symbol": s} for s in syms if s.startswith(symbolFilter)][:limit]},
                   cm_get_sme_stocks={"stocks": []}, cm_get_allstocks_status={"segmentCounts": {}})
    found, stated = NseSource(FakeMcp(), live).listings()
    assert {x.symbol for x in found} == set(syms) and stated is None


def test_nse_history_pages_back_and_reads_split_factors():
    def hist(symbol, months, endDate):
        end = D2 if endDate == "today" else date.fromisoformat(endDate)
        start = end - timedelta(days=91)
        return {"from_date": str(start), "data": [{"date": str(start + timedelta(days=k)), "open": 10, "high": 11, "low": 9, "close": 10,
                                                   "prevClose": 10, "volume": 5} for k in range(0, 91, 7)]}
    src = NseSource(FakeMcp(get_stock_history=hist, get_corporate_actions={"actions": [
        {"exDate": "2026-06-01", "actionType": "BONUS", "purpose": "Bonus 1:1", "adjustmentFactor": 0.5}, {"exDate": "junk"}]}), FakeMcp())
    q, acts = src.history("INFY", D2)
    assert q[0].session >= D2 - timedelta(days=366) and q == sorted(q, key=lambda x: x.session) and len(q) > 40
    assert acts == [{"date": "2026-06-01", "type": "BONUS", "text": "Bonus 1:1", "factor": 0.5}]


class Resp:
    def __init__(self, body=None, status=200, text=None, headers=None):
        self.status_code, self._b, self.headers = status, body, headers or {}
        self.text = text if text is not None else json.dumps(body)

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self):
        pass


def test_mcp_client_speaks_the_protocol_and_hides_errors(monkeypatch):
    c = McpClient("https://example.test/mcp", pause=0)
    sent = []

    def post(url, json, timeout):  # noqa: A002
        sent.append(json["method"])
        if json["method"] == "tools/call":
            return Resp({"result": {"isError": json["params"]["name"] == "bad", "content": [{"type": "text", "text": '{"a": 1}'}]}})
        return Resp({"result": {}}, headers={"mcp-session-id": "s1"})
    monkeypatch.setattr(c.http, "post", post)
    assert c.call("ok") == {"a": 1} and sent == ["initialize", "notifications/initialized", "tools/call"]
    assert c.http.headers["Mcp-Session-Id"] == "s1"
    with pytest.raises(SourceError, match="could not answer"):
        c.call("bad")


class UsHttp:
    """Grouped bars for D1 and D2 only; D2 can be 'not released yet'."""

    def __init__(self, hold=False, status=200):
        self.hold, self.status, self.seen = hold, status, []

    def get(self, url, headers=None, timeout=None):
        self.seen.append((url, headers))
        if "nasdaqlisted" in url:
            return Resp(text="Symbol|Security Name|M|Test|F|R|ETF|N\nAAPL|Apple Inc.|Q|N|N|100|N|N\nZZZT|Test|Q|Y|N|100|N|N\nFile Creation Time: x|||||||")
        if "otherlisted" in url:
            return Resp(text="ACT|Name|Ex|CQS|ETF|R|Test|N\nF|Ford Motor|N|F|N|100|N|F\nSPY|SPDR|P|SPY|Y|100|N|SPY\nFile Creation Time: x||||||")
        if self.status != 200:
            return Resp({}, self.status)
        d = next((x for x in (D1, D2) if str(x) in url), None)
        if d is None:
            return Resp({"resultsCount": 0})
        if d == D2 and self.hold:
            return Resp({}, 403)
        c = 100 if d == D1 else 110
        return Resp({"results": [{"T": t, "o": c, "h": c + 1, "l": c - 1, "c": c, "v": 1e6} for t in ("AAPL", "F", "WARRANT.X")]})


def test_us_day_names_filters_and_key_stays_in_the_header():
    http = UsHttp()
    day = UsSource("secret-key", http).latest_day(date(2026, 12, 1), None)
    assert day.session == D2 and {q.symbol for q in day.quotes} == {"AAPL", "F"}
    assert {x.symbol: x.segment for x in day.listings} == {"AAPL": "main", "F": "main", "SPY": "fund"}
    assert all("secret-key" not in u for u, _ in http.seen)
    assert UsSource("k", UsHttp(hold=True)).latest_day(date(2026, 12, 1), None).session == D1
    assert UsSource("k", UsHttp()).latest_day(date(2026, 12, 1), D2) is None
    with pytest.raises(SourceError, match="rejected the API key"):
        UsSource("k", UsHttp(status=401)).latest_day(date(2026, 12, 1), None)


def test_us_needs_a_key(monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    assert not service.configured("usa") and service.configured("india")


# ---- schedule -------------------------------------------------------------------------------

def ist(y, m, d, hh, mm=0):
    return datetime(y, m, d, hh, mm, tzinfo=service.TZ["india"]).astimezone(timezone.utc)


def test_expected_session_waits_for_evening_and_skips_weekends():
    assert expected_session("india", ist(2026, 11, 30, 18)) == D1  # Monday before 19:00 -> Friday
    assert expected_session("india", ist(2026, 11, 30, 19)) == D2
    assert expected_session("india", ist(2026, 11, 29, 20)) == D1  # Sunday
    ny = datetime(2026, 12, 1, 0, 10, tzinfo=service.TZ["usa"])
    assert expected_session("usa", ny) == D1 and expected_session("usa", ny + timedelta(minutes=30)) == D2


def test_runs_at_the_us_open_and_the_india_open():
    # Monday: India opens 09:15 IST, the US at 09:30 New York (20:00 IST in winter).
    assert last_open(ist(2026, 11, 30, 9, 15)) == ist(2026, 11, 30, 9, 15)
    assert last_open(ist(2026, 11, 30, 19, 59)) == ist(2026, 11, 30, 9, 15)
    assert last_open(ist(2026, 11, 30, 20)) == ist(2026, 11, 30, 20) and next_open(ist(2026, 11, 30, 20)) == ist(2026, 12, 1, 9, 15)
    # Weekend: after Friday's US open the next run is Monday's India open.
    assert last_open(ist(2026, 11, 29, 12)) == ist(2026, 11, 27, 20) and next_open(ist(2026, 11, 29, 12)) == ist(2026, 11, 30, 9, 15)
    # Summer time in New York moves the US open to 19:00 IST.
    assert last_open(ist(2027, 7, 1, 19)) == ist(2027, 7, 1, 19) and next_open(ist(2027, 7, 1, 18, 59)) == ist(2027, 7, 1, 19)


def test_yahoo_asks_only_for_finished_days(monkeypatch):
    from finsight.data import download_yfinance
    from finsight.db import import_cli
    seen = []
    monkeypatch.setattr(download_yfinance, "main", lambda argv: seen.append(argv) or 0)
    monkeypatch.setattr(import_cli, "main", lambda argv: 0)
    us_open, india_open = ist(2026, 11, 30, 20), ist(2026, 12, 1, 9, 15)
    for market, when in (("india", us_open), ("usa", us_open), ("india", india_open), ("usa", india_open)):
        service.update_yahoo(market, when)
    # At the US open India's Monday is done but the US Monday is only starting; by the India open it's done too.
    assert [a[a.index("--end") + 1] for a in seen] == ["2026-11-30", "2026-11-29", "2026-11-30", "2026-11-30"]


def test_newest_snapshot_wins_when_two_were_made_on_one_day(tmp_path):
    from finsight.data.download_yfinance import latest_snapshot
    from finsight.data.symbols import get_instrument
    d = tmp_path / "usa" / "AAPL"
    d.mkdir(parents=True)
    for end in ("2026-12-02", "2026-12-01"):
        (d / f"AAPL_1d_2005-01-01_{end}_20261202.csv").write_text("x")
    assert "2026-12-02_20261202" in latest_snapshot(get_instrument("AAPL"), tmp_path).name


def add(s, when, status="succeeded", market="india"):
    s.add(MarketFetch(market=market, status=status, requested_by="schedule", created_at=when, finished_at=when))
    s.flush()


@pytest.mark.db
def test_each_opening_runs_once_and_nothing_runs_in_between(session_factory):  # noqa: F811
    with session_factory.begin() as s:
        s.add(MarketReview(market="india", session_date=D1, verdict="good", report={}))
        s.flush()
        assert plan(s, "india", ist(2026, 11, 30, 9, 15)) == "first"
        add(s, ist(2026, 11, 30, 9, 15))
        for hour in (9, 12, 18, 19):  # today's prices are published at 19:00, but the next run is the US open
            assert plan(s, "india", ist(2026, 11, 30, hour, 45)) is None
        assert plan(s, "india", ist(2026, 11, 30, 20)) == "first"
        s.add(MarketReview(market="india", session_date=D2, verdict="good", report={}))
        add(s, ist(2026, 11, 30, 20))
        assert plan(s, "india", ist(2026, 12, 1, 9)) is None and plan(s, "india", ist(2026, 12, 1, 9, 15)) == "first"


@pytest.mark.db
def test_retries_hourly_and_catches_up(session_factory):  # noqa: F811
    with session_factory.begin() as s:
        assert plan(s, "india", ist(2026, 11, 30, 23)) == "first"  # the computer was off at 20:00
        add(s, ist(2026, 11, 30, 23), "failed")
        assert plan(s, "india", ist(2026, 11, 30, 23, 30)) is None and plan(s, "india", ist(2026, 12, 1, 0)) == "retry"
        add(s, ist(2026, 12, 1, 0), "no_new_data")  # expected today's session but the source has nothing newer
        assert plan(s, "india", ist(2026, 12, 1, 1)) == "retry"
        add(s, ist(2026, 12, 1, 1), "no_new_data")
        add(s, ist(2026, 12, 1, 2), "no_new_data")
        assert plan(s, "india", ist(2026, 12, 1, 4)) is None  # a holiday: give up until the next opening
        assert plan(s, "india", ist(2026, 12, 1, 9, 15)) == "first"


@pytest.mark.db
def test_tick_runs_queued_requests_once_and_survives_yahoo_failure(session_factory):  # noqa: F811
    with session_factory.begin() as s:
        s.add_all([MarketFetch(market="india", status="queued", requested_by="admin"),
                   MarketReview(market="india", session_date=D2, verdict="good", report={})])
        s.execute(update(MarketFetch).values(created_at=ist(2026, 11, 30, 20, 1)))
    ran = []

    def yahoo(m):
        raise RuntimeError("offline")

    def run(f, m, fetch_id, now, refresh):
        ran.append((m, fetch_id, refresh))
        service._finish(f, fetch_id, status="succeeded")
    now = ist(2026, 11, 30, 20, 2)
    assert tick(session_factory, now, run=run, yahoo=yahoo) == ["india", "usa"] and ran[0][1] is not None and ran[0][2] is True
    assert len(ran) == 1  # no Massive key: the US run refreshes the model stocks only
    assert tick(session_factory, now, run=run, yahoo=None) == []


@pytest.mark.db
def test_without_a_key_us_model_stocks_refresh_at_each_opening(session_factory):  # noqa: F811
    seen = []
    for when in (ist(2026, 11, 30, 20), ist(2026, 11, 30, 23), ist(2026, 12, 1, 8), ist(2026, 12, 1, 9, 15), ist(2026, 12, 1, 15)):
        tick(session_factory, when, run=lambda f, m, fetch_id, now, refresh: run_fetch(f, m, nse(), now=now, refresh=refresh),
             yahoo=seen.append)
    assert seen.count("usa") == 2 and seen.count("india") == 2


# ---- storing and reviewing ------------------------------------------------------------------

def checks(report):
    return {c["key"]: c["status"] for c in report["checks"]}


@pytest.mark.db
def test_fetch_stores_reviews_and_is_idempotent(session_factory):  # noqa: F811
    fid = run_fetch(session_factory, "india", nse())
    with session_factory() as s:
        f = s.get(MarketFetch, fid)
        assert (f.status, f.session_date, f.listed, f.received, f.inserted) == ("succeeded", D2, 120, 120, 120)
        rep = s.scalar(select(MarketReview.report))
        assert rep["verdict"] == "good" and rep["counts"]["up"] == 80 and rep["counts"]["down"] == 40
        assert "80 stocks rose and 40 fell" in rep["sentence"] and len(rep["gainers"]) == 10
        assert rep["gainers"][0]["change_pct"] > 0 > rep["losers"][0]["change_pct"]
    again = run_fetch(session_factory, "india", nse())
    with session_factory() as s:
        assert s.get(MarketFetch, again).status == "no_new_data"
        assert s.scalar(select(func.count()).select_from(MarketBar)) == 120


@pytest.mark.db
@pytest.mark.parametrize("kw, key, status", [
    (dict(missing=[f"A{i:03d}" for i in range(20)]), "coverage", "bad"),
    (dict(broken=[f"A{i:03d}" for i in range(10)]), "prices", "bad"),
    (dict(stated=140), "listing", "bad"),
    (dict(up=10), "breadth", "bad"),
    (dict(old=[f"A{i:03d}" for i in range(60)]), "traded", "warn")])
def test_review_notices_bad_data(session_factory, kw, key, status):  # noqa: F811
    run_fetch(session_factory, "india", nse(**kw))
    with session_factory() as s:
        rep = s.scalar(select(MarketReview.report))
        assert checks(rep)[key] == status and rep["verdict"] in ("bad", "check")


@pytest.mark.db
def test_bad_data_is_fetched_again_but_not_forever(session_factory):  # noqa: F811
    bad = dict(missing=[f"A{i:03d}" for i in range(20)])
    t = ist(2026, 11, 30, 20)
    with session_factory() as s:
        assert plan(s, "india", t) == "first"
    for k in range(service.MAX_TRIES):
        run_fetch(session_factory, "india", nse(**bad), now=t + timedelta(hours=k))
        with session_factory.begin() as s:
            s.execute(update(MarketFetch).values(finished_at=MarketFetch.created_at))
        with session_factory() as s:
            assert plan(s, "india", t + timedelta(hours=k, minutes=61)) == ("retry" if k < service.MAX_TRIES - 1 else None)


@pytest.mark.db
def test_the_second_opening_picks_up_corrections(session_factory):  # noqa: F811
    run_fetch(session_factory, "india", nse())
    src = nse()
    inner = src.eod.tools["get_bulk_quote"]

    def quotes(symbols):
        out = inner(symbols)
        for q in out["quotes"]:
            if q["symbol"] == "A002":
                q.update(close=102.5)
        return out
    src.eod.tools["get_bulk_quote"] = quotes
    fid = run_fetch(session_factory, "india", src, refresh=True)
    with session_factory() as s:
        f = s.get(MarketFetch, fid)
        assert (f.status, f.inserted, f.updated) == ("succeeded", 0, 1)


@pytest.mark.db
def test_second_day_checks_continuity_dropouts_and_extreme_moves(session_factory):  # noqa: F811
    run_fetch(session_factory, "india", nse(session=D1))
    src = nse()
    inner = src.eod.tools["get_bulk_quote"]

    def quotes(symbols):
        out = inner(symbols)
        for q in out["quotes"]:
            if q["symbol"] == "A010":
                q.update(open=40, high=41, low=39, close=40)  # looks like a split
        return out
    src.eod.tools.update(get_bulk_quote=quotes, get_corporate_actions={"actions": []})
    run_fetch(session_factory, "india", src)
    with session_factory() as s:
        rep = s.scalar(select(MarketReview.report).where(MarketReview.session_date == D2))
        st = checks(rep)
        assert st["dropout"] == "ok" and st["continuity"] == "warn"  # stand-in prev_close is not yesterday's close
        assert any(e.startswith("A010 ") for c in rep["checks"] if c["key"] == "extreme" for e in c["examples"])
        assert "A010" not in [x["symbol"] for x in rep["losers"]]


@pytest.mark.db
def test_split_day_is_not_shown_as_a_crash(session_factory):  # noqa: F811
    src, asked = nse(), []
    inner = src.eod.tools["get_bulk_quote"]

    def quotes(symbols):
        out = inner(symbols)
        for q in out["quotes"]:
            if q["symbol"] in ("A010", "A011"):
                q.update(prev_close=q["close"] * 2)  # halved overnight
        return out

    def actions(symbol, fromDate, toDate):
        asked.append(symbol)
        return {"actions": [{"exDate": str(D2), "actionType": "BONUS", "purpose": "Bonus 1:1", "adjustmentFactor": 0.5}]
                if symbol == "A010" else []}
    src.eod.tools.update(get_bulk_quote=quotes, get_corporate_actions=actions)
    run_fetch(session_factory, "india", src)
    with session_factory() as s:
        c10 = s.scalar(select(ListedCompany).where(ListedCompany.symbol == "A010"))
        assert sorted(asked) == ["A010", "A011"] and c10.actions[0]["factor"] == 0.5
        assert s.scalar(select(MarketBar.prev_close).where(MarketBar.company_id == c10.id)) == pytest.approx(110)
        rep = s.scalar(select(MarketReview.report))
        ext = next(c for c in rep["checks"] if c["key"] == "extreme")["examples"]
        assert ext == ["A011 -50.0%"] and checks(rep)["actions"] == "ok"


def test_non_companies_are_left_out_of_the_list_and_the_count():
    rows = ["RELIANCE", "NIFTYINAV", "PRAXIS-RE3", "NIFTYBEES"]
    live = FakeMcp(cm_get_equity_stocks=lambda limit, symbolFilter: {"stocks": [{"symbol": s} for s in rows if s.startswith(symbolFilter)]},
                   cm_get_sme_stocks={"stocks": []}, cm_get_allstocks_status={"segmentCounts": {"EQUITY": 4}})
    found, stated = NseSource(FakeMcp(), live).listings()
    assert {x.symbol: x.segment for x in found} == {"RELIANCE": "main", "NIFTYBEES": "fund"} and stated == 2


@pytest.mark.db
def test_delisting_is_not_inferred_from_a_short_list(session_factory):  # noqa: F811
    run_fetch(session_factory, "india", nse(session=D1))
    run_fetch(session_factory, "india", nse(n=50, stated=120))
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(ListedCompany).where(ListedCompany.is_active)) == 120


@pytest.mark.db
def test_us_previous_close_comes_from_our_own_last_session(session_factory):  # noqa: F811
    run_fetch(session_factory, "usa", UsSource("k", UsHttp(hold=True)), now=datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
    run_fetch(session_factory, "usa", UsSource("k", UsHttp()), now=datetime(2026, 12, 1, 15, tzinfo=timezone.utc))
    with session_factory() as s:
        rep = s.scalar(select(MarketReview.report).where(MarketReview.session_date == D2))
        assert rep["gainers"][0]["change_pct"] == pytest.approx(10) and rep["gainers"][0]["name"] in ("Apple Inc.", "Ford Motor")


@pytest.mark.db
def test_source_failure_is_recorded_not_raised(session_factory):  # noqa: F811
    class Down:
        market = "india"

        def latest_day(self, today, known):
            raise SourceError("NSE is not reachable.")

    class Crash(Down):
        def latest_day(self, today, known):
            raise KeyError("secret detail")
    for src, text in ((Down(), "NSE is not reachable."), (Crash(), "Unexpected problem (KeyError). See the worker log.")):
        with session_factory() as s:
            f = s.get(MarketFetch, run_fetch(session_factory, "india", src))
            assert f.status == "failed" and f.message == text


@pytest.mark.db
def test_later_thinner_answer_does_not_erase_values(session_factory):  # noqa: F811
    run_fetch(session_factory, "india", nse())
    with session_factory.begin() as s:
        cid = s.scalar(select(ListedCompany.id).where(ListedCompany.symbol == "A001"))
        ins, upd = service.save_quotes(s, {"A001": cid}, [Quote("A001", D2, None, None, None, 101.0, None, None)], "x")
        assert (ins, upd) == (0, 0)
        ins, upd = service.save_quotes(s, {"A001": cid}, [Quote("A001", D2, None, None, None, 102.0, None, None)], "x")
        assert (ins, upd) == (0, 1)
    with session_factory() as s:
        bar = s.scalar(select(MarketBar).where(MarketBar.company_id == cid))
        assert bar.close == 102 and bar.volume == 1_000_000 and bar.open == 101


def test_split_adjustment_makes_prices_comparable():
    bars = [(date(2026, 5, 29), 200.0), (date(2026, 6, 1), 100.0), (date(2026, 6, 2), 110.0)]
    acts = [{"date": "2026-06-01", "type": "BONUS", "text": "", "factor": 0.5}]
    assert adjusted_closes(bars, acts, True) == [100.0, 100.0, 110.0]
    assert adjusted_closes(bars, acts, False) == [200.0, 100.0, 110.0]


def test_models_never_read_market_data():
    """NSE doesn't allow its data to train AI systems: keep the pipelines apart."""
    from finsight.core.config import REPO_ROOT
    for folder in ("forecasting", "rl", "backtesting", "rag"):
        for f in (REPO_ROOT / "backend" / "src" / "finsight" / folder).glob("*.py"):
            code = f.read_text(encoding="utf-8").replace("from finsight.market.service import run_forever", "")
            assert "MarketBar" not in code and "market_bars" not in code and "finsight.market" not in code, f.name


# ---- API ------------------------------------------------------------------------------------

@pytest.fixture
def c(db_url, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FINSIGHT_AUTH", "required")
    service._loads.clear()
    with session_factory.begin() as s:
        ensure_instruments(s)
        s.add_all([User(email="admin@test.local", password_hash=hash_password(PW), role="admin", is_active=True),
                   User(email="v@test.local", password_hash=hash_password(PW), role="viewer", is_active=True)])
    run_fetch(session_factory, "india", nse())
    run_fetch(session_factory, "usa", UsSource("k", UsHttp()), now=datetime(2026, 12, 1, 15, tzinfo=timezone.utc))

    class Src:
        market = "india"

        def history(self, symbol, today):
            days = [D2 - timedelta(days=k) for k in range(366) if (D2 - timedelta(days=k)).weekday() < 5]
            return [Quote(symbol, d, 10, 11, 9, 10.0, 10.0, 5) for d in sorted(days)[:-1]], []
    monkeypatch.setattr(service, "make_source", lambda m: Src())
    with TestClient(create_app(create_engine(db_url))) as client:
        yield client


def login(c, email):
    c.cookies.clear()
    assert c.post("/api/v1/auth/login", json={"email": email, "password": PW}).status_code == 200


def test_search_review_and_company_page(c):
    assert c.get("/api/v1/market/review").status_code == 401
    login(c, "v@test.local")
    r = c.get("/api/v1/market/review").json()
    assert r["session_date"] == "2026-11-30" and r["verdict"] == "good"
    found = c.get("/api/v1/market/companies", params={"q": "a01", "size": 5}).json()
    assert found["total"] == 10 and found["items"][0]["symbol"].startswith("IN:A01")
    assert c.get("/api/v1/market/companies", params={"q": "%"}).json()["total"] == 0  # wildcards are plain text
    rise = c.get("/api/v1/market/companies", params={"sort": "change"}).json()["items"]
    assert rise[0]["change_pct"] >= rise[-1]["change_pct"]
    d = c.get("/api/v1/market/company", params={"key": "IN:A010"}).json()
    assert d["note"] is None and len(d["bars"]) > 200 and d["company"]["year"] and d["company"]["price"] == 110
    assert c.get("/api/v1/market/company", params={"key": "IN:NOPE"}).status_code == 404
    assert c.get("/api/v1/market/company", params={"key": "IN:a' OR 1"}).status_code == 422


def test_us_data_is_admin_only_everywhere(c):
    login(c, "v@test.local")
    for url in ("/api/v1/market/review?market=usa", "/api/v1/market/companies?market=usa", "/api/v1/market/company?key=US:F",
                "/api/v1/market/status"):
        assert c.get(url).status_code == 403, url
    assert c.put("/api/v1/watchlist", json={"symbols": ["US:F"]}).status_code == 403
    assert c.post("/api/v1/market/fetch", json={"market": "india"}).status_code == 403
    login(c, "admin@test.local")
    assert c.get("/api/v1/market/review?market=usa").json()["session_date"] == "2026-11-30"
    # A US company already on a list disappears if the person stops being an admin.
    assert c.put("/api/v1/watchlist", json={"symbols": ["US:F"]}).status_code == 200
    assert [i["symbol"] for i in c.get("/api/v1/overview").json()["items"]][-1] == "US:F"


def test_losing_admin_hides_us_companies_from_the_list(c, session_factory):  # noqa: F811
    login(c, "admin@test.local")
    c.put("/api/v1/watchlist", json={"symbols": ["US:F", "IN:A001"]})
    with session_factory.begin() as s:
        s.scalar(select(User).where(User.email == "admin@test.local")).role = "viewer"
    assert c.get("/api/v1/watchlist").json()["symbols"] == ["IN:A001"]
    assert "US:F" not in [i["symbol"] for i in c.get("/api/v1/overview").json()["items"]]


def test_followed_companies_keep_their_rich_page_and_lists_mix(c, session_factory):  # noqa: F811
    with session_factory.begin() as s:
        s.add(ListedCompany(market="india", symbol="INFY", segment="main", is_active=True, first_seen=D2, last_seen=D2))
    login(c, "v@test.local")
    it = c.get("/api/v1/market/companies", params={"q": "INFY"}).json()["items"][0]
    assert it["symbol"] == "INFY.NS" and it["name"] == "Infosys"
    c.put("/api/v1/watchlist", json={"symbols": ["IN:A003", "INFY.NS", "IN:A001"]})
    assert c.get("/api/v1/watchlist").json()["symbols"] == ["IN:A003", "INFY.NS", "IN:A001"]
    mine = [i for i in c.get("/api/v1/overview").json()["items"] if i["source"] == "market"]
    assert [m["symbol"] for m in mine] == ["IN:A003", "IN:A001"] and mine[0]["change_pct"] is not None


def test_history_failure_still_shows_what_we_have(c, monkeypatch):
    class Down:
        market = "india"

        def history(self, symbol, today):
            raise SourceError("down")
    monkeypatch.setattr(service, "make_source", lambda m: Down())
    login(c, "v@test.local")
    d = c.get("/api/v1/market/company", params={"key": "IN:A010"}).json()
    assert "couldn't be loaded" in d["note"] and len(d["bars"]) == 1
    monkeypatch.setattr(service, "MAX_LOADS_PER_HOUR", 1)
    assert "limited" in c.get("/api/v1/market/company", params={"key": "IN:A011"}).json()["note"]


def test_local_mode_sends_its_own_list(c, monkeypatch):
    monkeypatch.setenv("FINSIGHT_AUTH", "disabled")
    got = [i["symbol"] for i in c.get("/api/v1/overview?local=IN:A003,junk,IN:NOPE,US:F").json()["items"] if i["source"] == "market"]
    assert got == ["IN:A003", "US:F"]
    monkeypatch.setenv("FINSIGHT_AUTH", "required")
    login(c, "v@test.local")
    assert not [i for i in c.get("/api/v1/overview?local=IN:A003").json()["items"] if i["source"] == "market"]


def test_admin_status_and_fetch_request(c):
    login(c, "admin@test.local")
    st = {m["market"]: m for m in c.get("/api/v1/market/status").json()["markets"]}
    assert c.get("/api/v1/market/status").json()["next_run"]
    assert st["india"]["companies"] == 120 and st["india"]["runs"][0]["status"] == "succeeded" and st["usa"]["configured"] is False
    assert c.post("/api/v1/market/fetch", json={"market": "india"}).status_code == 202
    assert c.post("/api/v1/market/fetch", json={"market": "india"}).json()["error"]["code"] == "already_running"
    assert c.post("/api/v1/market/fetch", json={"market": "usa"}).json()["error"]["code"] == "not_configured"


def test_unused_dangerous_server_tools_are_never_named():
    """NSE's server also exposes a maintenance tool; our code must never call it."""
    from pathlib import Path
    assert "force_gc" not in Path(sources.__file__).read_text(encoding="utf-8")
    assert isinstance(Day("india", D2, [Listing("A", "main")], [], "x").quotes, list)
