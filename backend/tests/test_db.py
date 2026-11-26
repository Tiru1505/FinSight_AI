"""PostgreSQL integration tests. Need TEST_DATABASE_URL (see .env.example) and
`docker compose up -d`. Skipped automatically when the database is unreachable."""

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from conftest import make_yf_frame
from finsight.core.config import REPO_ROOT
from finsight.core.config import test_database_url as configured_test_url
from finsight.data.process import process_snapshot
from finsight.db.importer import import_snapshot
from finsight.db.models import DailyBar, DataSnapshot, Instrument
from snapshot_helpers import write_snapshot

pytestmark = pytest.mark.db


def _alembic_cfg(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "backend" / "alembic.ini"))
    cfg.attributes["database_url"] = url
    return cfg


@pytest.fixture(scope="module")
def db_url():
    url = configured_test_url()
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")
    try:
        with create_engine(url, connect_args={"connect_timeout": 5}).connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        pytest.skip(f"test database unreachable: {type(exc).__name__}")
    return url


@pytest.fixture
def session_factory(db_url):
    cfg = _alembic_cfg(db_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def _import(factory, processed):
    with factory.begin() as s:
        return import_snapshot(s, processed)


def _bar_count(factory):
    with factory() as s:
        return s.scalar(select(func.count()).select_from(DailyBar))


def test_migrations_match_models(db_url, session_factory):
    command.check(_alembic_cfg(db_url))  # raises if models and migrations drift


def test_downgrade_and_upgrade_round_trip(db_url, session_factory):
    cfg = _alembic_cfg(db_url)
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_import_is_idempotent(tmp_path, session_factory):
    processed = process_snapshot(write_snapshot(tmp_path), tmp_path)
    first = _import(session_factory, processed)
    assert first.status == "imported" and first.inserted == 30
    second = _import(session_factory, processed)
    assert second.status == "already_imported"
    assert _bar_count(session_factory) == 30
    with session_factory() as s:
        assert s.scalar(select(func.count()).select_from(DataSnapshot)) == 1
        assert s.scalar(select(func.count()).select_from(Instrument)) == 8


def test_duplicate_bar_is_rejected_by_primary_key(tmp_path, session_factory):
    processed = process_snapshot(write_snapshot(tmp_path), tmp_path)
    res = _import(session_factory, processed)
    with pytest.raises(IntegrityError):
        with session_factory.begin() as s:
            bar = s.scalars(select(DailyBar).limit(1)).one()
            s.execute(DailyBar.__table__.insert().values(
                instrument_id=bar.instrument_id, session_date=bar.session_date,
                open=1, high=1, low=1, close=1, snapshot_id=res.snapshot_id))


def test_check_constraint_rejects_impossible_bar(tmp_path, session_factory):
    processed = process_snapshot(write_snapshot(tmp_path), tmp_path)
    res = _import(session_factory, processed)
    with pytest.raises(IntegrityError):
        with session_factory.begin() as s:
            iid = s.scalar(select(Instrument.id).where(Instrument.symbol == "AAPL"))
            s.execute(DailyBar.__table__.insert().values(
                instrument_id=iid, session_date="2030-01-01", open=10, high=9, low=8, close=9,
                snapshot_id=res.snapshot_id))


def test_newer_snapshot_updates_only_revised_rows(tmp_path, session_factory):
    base = make_yf_frame()
    old = process_snapshot(write_snapshot(tmp_path, frame=base, day=13), tmp_path)
    _import(session_factory, old)

    revised = base.copy()
    revised.iloc[3, revised.columns.get_loc("Adj Close")] *= 0.98  # provider revision
    new = process_snapshot(write_snapshot(tmp_path, frame=revised, day=14), tmp_path)
    res = _import(session_factory, new)
    assert (res.inserted, res.updated, res.unchanged) == (0, 1, 29)
    with session_factory() as s:
        ids = s.scalars(select(DailyBar.snapshot_id).distinct()).all()
    assert sorted(ids) == sorted([old_id(session_factory, old), res.snapshot_id])


def old_id(factory, processed):
    with factory() as s:
        return s.scalar(select(DataSnapshot.id).where(DataSnapshot.raw_sha256 == processed.raw_sha256))


def test_older_snapshot_never_overwrites_newer_values(tmp_path, session_factory):
    base = make_yf_frame()
    revised = base.copy()
    revised.iloc[3, revised.columns.get_loc("Adj Close")] *= 0.98
    newer = process_snapshot(write_snapshot(tmp_path, frame=revised, day=14), tmp_path)
    older = process_snapshot(write_snapshot(tmp_path, frame=base, day=13), tmp_path)
    _import(session_factory, newer)
    res = _import(session_factory, older)
    assert res.status == "imported" and res.updated == 0 and res.inserted == 0
    with session_factory() as s:
        adj = s.scalars(select(DailyBar.adj_close).order_by(DailyBar.session_date)).all()
    assert adj[3] == pytest.approx(revised["Adj Close"].iloc[3])


def test_invalid_snapshot_is_rejected(tmp_path, session_factory):
    bad = make_yf_frame()
    bad.iloc[0, bad.columns.get_loc("High")] = 1.0
    processed = process_snapshot(write_snapshot(tmp_path, frame=bad), tmp_path)
    res = _import(session_factory, processed)
    assert res.status == "rejected"
    assert _bar_count(session_factory) == 0


def test_null_values_are_stored_as_null(tmp_path, session_factory):
    frame = make_yf_frame()
    frame.iloc[2, frame.columns.get_loc("Volume")] = float("nan")
    processed = process_snapshot(write_snapshot(tmp_path, frame=frame), tmp_path)
    _import(session_factory, processed)
    with session_factory() as s:
        vols = s.scalars(select(DailyBar.volume).order_by(DailyBar.session_date)).all()
    assert vols[2] is None and vols[3] is not None
