"""Canonical storage schema (SQLAlchemy 2 typed ORM).

- `instruments`: one row per configured symbol.
- `data_snapshots`: one row per imported raw snapshot (provenance + manifest).
- `daily_bars`: canonical bars keyed by (instrument_id, session_date). Each row points
  at the snapshot that supplied its current values.

All timestamps are timezone-aware UTC. `session_date` is an exchange-local date.
"""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (BigInteger, CheckConstraint, Date, DateTime, Double, ForeignKey,
                        Integer, MetaData, String, UniqueConstraint, func, text, true)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING)


class Instrument(Base):
    __tablename__ = "instruments"
    __table_args__ = (
        CheckConstraint("market IN ('india', 'usa')", name="market_valid"),
        CheckConstraint("kind IN ('equity', 'index')", name="kind_valid"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True)
    market: Mapped[str] = mapped_column(String(16))
    exchange: Mapped[str] = mapped_column(String(16))
    currency: Mapped[str] = mapped_column(String(3))
    timezone: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    snapshots: Mapped[list[DataSnapshot]] = relationship(back_populates="instrument")


class DataSnapshot(Base):
    __tablename__ = "data_snapshots"
    __table_args__ = (
        UniqueConstraint("instrument_id", "raw_sha256", name="uq_data_snapshots_instrument_raw_sha256"),
        CheckConstraint("requested_start < requested_end_exclusive", name="requested_range_valid"),
        CheckConstraint("row_count >= 0", name="row_count_nonnegative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"), index=True)
    provider: Mapped[str] = mapped_column(String(64))
    raw_path: Mapped[str] = mapped_column(String(512))  # repo-relative
    raw_sha256: Mapped[str] = mapped_column(String(64))
    processed_path: Mapped[str] = mapped_column(String(512))
    processed_content_hash: Mapped[str] = mapped_column(String(64))
    transform_version: Mapped[str] = mapped_column(String(32))
    requested_start: Mapped[date] = mapped_column(Date)
    requested_end_exclusive: Mapped[date] = mapped_column(Date)
    first_session: Mapped[date | None] = mapped_column(Date)
    last_session: Mapped[date | None] = mapped_column(Date)
    row_count: Mapped[int] = mapped_column(Integer)
    downloaded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    imported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    manifest: Mapped[dict] = mapped_column(JSONB)

    instrument: Mapped[Instrument] = relationship(back_populates="snapshots")


class DailyBar(Base):
    __tablename__ = "daily_bars"
    __table_args__ = (
        # Missing provider values stay NULL; constraints apply to values that exist.
        CheckConstraint("open > 0 AND high > 0 AND low > 0 AND close > 0", name="prices_positive"),
        CheckConstraint("high >= low", name="high_gte_low"),
        CheckConstraint("high >= open AND high >= close", name="high_is_max"),
        CheckConstraint("low <= open AND low <= close", name="low_is_min"),
        CheckConstraint("volume >= 0", name="volume_nonnegative"),
        CheckConstraint("adj_close > 0", name="adj_close_positive"),
    )

    instrument_id: Mapped[int] = mapped_column(
        ForeignKey("instruments.id", ondelete="RESTRICT"), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    open: Mapped[float | None] = mapped_column(Double)
    high: Mapped[float | None] = mapped_column(Double)
    low: Mapped[float | None] = mapped_column(Double)
    close: Mapped[float | None] = mapped_column(Double)
    adj_close: Mapped[float | None] = mapped_column(Double)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    dividends: Mapped[float | None] = mapped_column(Double)
    stock_splits: Mapped[float | None] = mapped_column(Double)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("data_snapshots.id", ondelete="RESTRICT"), index=True)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ForecastRun(Base):
    """One model evaluated on one instrument with a fixed data snapshot and config."""

    __tablename__ = "forecast_runs"
    __table_args__ = (
        CheckConstraint("horizon >= 1", name="horizon_positive"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # uuid4
    batch_id: Mapped[str] = mapped_column(String(36), index=True)  # runs created together
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"), index=True)
    model_name: Mapped[str] = mapped_column(String(64))
    model_version: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(64))
    horizon: Mapped[int] = mapped_column(Integer)
    feature_version: Mapped[str] = mapped_column(String(32))
    feature_config: Mapped[dict] = mapped_column(JSONB)
    split_config: Mapped[dict] = mapped_column(JSONB)
    boundaries: Mapped[dict] = mapped_column(JSONB)
    snapshot_ids: Mapped[list] = mapped_column(JSONB)  # data snapshots behind the bars used
    data_first_session: Mapped[date] = mapped_column(Date)
    data_last_session: Mapped[date] = mapped_column(Date)
    rows: Mapped[int] = mapped_column(Integer)
    warmup_dropped: Mapped[int] = mapped_column(Integer)
    purged: Mapped[int] = mapped_column(Integer)
    test_evaluated: Mapped[bool] = mapped_column()
    params: Mapped[dict] = mapped_column(JSONB)
    metrics: Mapped[dict] = mapped_column(JSONB)
    runtime_ms: Mapped[float] = mapped_column(Double)
    hardware: Mapped[dict] = mapped_column(JSONB)
    code_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ForecastJob(Base):
    """A queued request to evaluate models. Created by POST /api/v1/forecasts and executed
    by `finsight-worker`, never inside the HTTP request."""

    __tablename__ = "forecast_jobs"
    __table_args__ = (
        CheckConstraint("status IN ('queued', 'running', 'succeeded', 'failed')", name="status_valid"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), index=True)
    request: Mapped[dict] = mapped_column(JSONB)  # validated symbols, models, horizon
    progress: Mapped[str | None] = mapped_column(String(256))
    batch_id: Mapped[str | None] = mapped_column(String(36))
    result: Mapped[dict | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(String(2000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BacktestRun(Base):
    """One strategy backtested on one instrument over a fixed period (paper trading only)."""

    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"), index=True)
    strategy: Mapped[str] = mapped_column(String(64))
    forecast_run_id: Mapped[str | None] = mapped_column(ForeignKey("forecast_runs.id", ondelete="SET NULL"))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    period_label: Mapped[str] = mapped_column(String(32))  # e.g. "validation"
    params: Mapped[dict] = mapped_column(JSONB)
    costs: Mapped[dict] = mapped_column(JSONB)
    config: Mapped[dict] = mapped_column(JSONB)
    metrics: Mapped[dict] = mapped_column(JSONB)
    notes: Mapped[list] = mapped_column(JSONB)
    code_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BacktestPoint(Base):
    __tablename__ = "backtest_points"
    __table_args__ = (
        CheckConstraint("cash >= -0.000001", name="cash_nonnegative"),
        CheckConstraint("weight >= -0.000001 AND weight <= 1.000001", name="weight_bounds"),
    )

    run_id: Mapped[str] = mapped_column(ForeignKey("backtest_runs.id", ondelete="CASCADE"), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    equity: Mapped[float] = mapped_column(Double)
    cash: Mapped[float] = mapped_column(Double)
    shares: Mapped[float] = mapped_column(Double)
    weight: Mapped[float] = mapped_column(Double)
    close: Mapped[float] = mapped_column(Double)
    drawdown: Mapped[float] = mapped_column(Double)
    trade_shares: Mapped[float] = mapped_column(Double)
    trade_cost: Mapped[float] = mapped_column(Double)
    dividend_cash: Mapped[float] = mapped_column(Double)


class ReplayRun(Base):
    """A forecast replay: one model forecasting one month's daily path from a past cutoff.
    `touches_test_period` records whether the forecast window overlaps the sealed test
    segment of the current forecasting setup (kept as an audit trail)."""

    __tablename__ = "replay_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"), index=True)
    model_name: Mapped[str] = mapped_column(String(32))
    month: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    cutoff: Mapped[date] = mapped_column(Date)
    cutoff_price: Mapped[float] = mapped_column(Double)
    horizon_end: Mapped[date] = mapped_column(Date)
    params: Mapped[dict] = mapped_column(JSONB)
    scores: Mapped[dict | None] = mapped_column(JSONB)
    touches_test_period: Mapped[bool] = mapped_column()
    test_period_start: Mapped[date | None] = mapped_column(Date)
    code_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ReplayPoint(Base):
    __tablename__ = "replay_points"

    run_id: Mapped[str] = mapped_column(ForeignKey("replay_runs.id", ondelete="CASCADE"), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    q10: Mapped[float] = mapped_column(Double)
    q50: Mapped[float] = mapped_column(Double)
    q90: Mapped[float] = mapped_column(Double)
    actual: Mapped[float | None] = mapped_column(Double)


class Document(Base):
    """A user-provided research document (filing, report, permitted news). Vectors live in
    ChromaDB; this table is the authoritative record of source, rights and processing."""

    __tablename__ = "documents"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(128), unique=True)  # stable key for re-ingest/delete
    title: Mapped[str] = mapped_column(String(512))
    publisher: Mapped[str | None] = mapped_column(String(256))
    url: Mapped[str | None] = mapped_column(String(1024))
    published_date: Mapped[date | None] = mapped_column(Date)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sha256: Mapped[str] = mapped_column(String(64))
    license_note: Mapped[str] = mapped_column(String(1024))
    symbols: Mapped[list] = mapped_column(JSONB)
    mime_type: Mapped[str] = mapped_column(String(64))
    pages: Mapped[int | None] = mapped_column(Integer)
    chunk_count: Mapped[int] = mapped_column(Integer)
    embedding_model: Mapped[str] = mapped_column(String(128))
    chunking: Mapped[dict] = mapped_column(JSONB)
    flags: Mapped[list] = mapped_column(JSONB)  # e.g. suspected prompt-injection text
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentChunk(Base):
    __tablename__ = "document_chunks"
    __table_args__ = (UniqueConstraint("document_id", "ordinal", name="uq_document_chunks_document_ordinal"),)

    id: Mapped[str] = mapped_column(String(80), primary_key=True)  # "<document id>:<ordinal>"
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String)
    char_start: Mapped[int] = mapped_column(Integer)
    char_end: Mapped[int] = mapped_column(Integer)
    suspicious: Mapped[bool] = mapped_column()


class AssistantQuery(Base):
    """Audit log of assistant questions: what was retrieved, which tools ran, what was cited."""

    __tablename__ = "assistant_queries"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    question: Mapped[str] = mapped_column(String(2000))
    symbols: Mapped[list] = mapped_column(JSONB)
    provider: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(128))
    retrieved_chunk_ids: Mapped[list] = mapped_column(JSONB)
    tools_used: Mapped[list] = mapped_column(JSONB)
    answer: Mapped[dict] = mapped_column(JSONB)
    latency_ms: Mapped[float] = mapped_column(Double)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("role IN ('admin', 'viewer')", name="role_valid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True)  # stored lower-case
    password_hash: Mapped[str | None] = mapped_column(String(256))  # None = Google sign-in only
    google_sub: Mapped[str | None] = mapped_column(String(255), unique=True)  # Google's stable account id
    display_name: Mapped[str | None] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))
    is_active: Mapped[bool] = mapped_column()
    # False = waiting for an admin. A waiting account is also inactive, so it can't sign in.
    approved: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserSession(Base):
    """Server-side session. Only the SHA-256 of the cookie token is stored."""

    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(256))


class WatchlistItem(Base):
    """One stock in a person's own list."""

    __tablename__ = "watchlist_items"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class WatchlistCompany(Base):
    """One whole-market company in a person's list (position is shared with WatchlistItem)."""

    __tablename__ = "watchlist_companies"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("listed_companies.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class ListedCompany(Base):
    """Every company listed on a market. Not used for model training (see finsight.market)."""

    __tablename__ = "listed_companies"
    __table_args__ = (UniqueConstraint("market", "symbol", name="uq_listed_companies_market_symbol"),
                      CheckConstraint("market IN ('india', 'usa')", name="market_valid"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    market: Mapped[str] = mapped_column(String(16))
    symbol: Mapped[str] = mapped_column(String(32))
    name: Mapped[str | None] = mapped_column(String(256))
    segment: Mapped[str] = mapped_column(String(16))  # main | sme | fund
    is_active: Mapped[bool] = mapped_column()
    first_seen: Mapped[date] = mapped_column(Date)
    last_seen: Mapped[date] = mapped_column(Date)
    history_loaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    actions: Mapped[list] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))


class MarketBar(Base):
    """One company, one session, as the exchange or licensed source reported it (unadjusted for India)."""

    __tablename__ = "market_bars"
    __table_args__ = (CheckConstraint("close > 0", name="close_positive"),
                      CheckConstraint("volume >= 0", name="volume_nonnegative"))

    company_id: Mapped[int] = mapped_column(ForeignKey("listed_companies.id", ondelete="CASCADE"), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True, index=True)
    open: Mapped[float | None] = mapped_column(Double)
    high: Mapped[float | None] = mapped_column(Double)
    low: Mapped[float | None] = mapped_column(Double)
    close: Mapped[float] = mapped_column(Double)
    prev_close: Mapped[float | None] = mapped_column(Double)
    volume: Mapped[int | None] = mapped_column(BigInteger)
    source: Mapped[str] = mapped_column(String(32))
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MarketFetch(Base):
    """One attempt to fetch a market's latest session."""

    __tablename__ = "market_fetches"
    __table_args__ = (CheckConstraint("status IN ('queued', 'running', 'succeeded', 'no_new_data', 'failed')",
                                      name="status_valid"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    market: Mapped[str] = mapped_column(String(16), index=True)
    status: Mapped[str] = mapped_column(String(16))
    requested_by: Mapped[str] = mapped_column(String(16))  # schedule | admin | terminal
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_date: Mapped[date | None] = mapped_column(Date)
    listed: Mapped[int | None] = mapped_column(Integer)
    received: Mapped[int | None] = mapped_column(Integer)
    inserted: Mapped[int | None] = mapped_column(Integer)
    updated: Mapped[int | None] = mapped_column(Integer)
    message: Mapped[str | None] = mapped_column(String(1000))


class MarketReview(Base):
    """The automatic review of one market's session."""

    __tablename__ = "market_reviews"

    market: Mapped[str] = mapped_column(String(16), primary_key=True)
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)
    verdict: Mapped[str] = mapped_column(String(8))  # good | check | bad
    report: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ForecastPrediction(Base):
    __tablename__ = "forecast_predictions"

    run_id: Mapped[str] = mapped_column(ForeignKey("forecast_runs.id", ondelete="CASCADE"), primary_key=True)
    segment: Mapped[str] = mapped_column(String(16), primary_key=True)  # walk_forward | validation | test
    session_date: Mapped[date] = mapped_column(Date, primary_key=True)  # forecast cutoff
    fold: Mapped[int | None] = mapped_column(Integer)
    target_date: Mapped[date] = mapped_column(Date)  # session whose close realises the label
    y_true: Mapped[float] = mapped_column(Double)
    y_pred: Mapped[float] = mapped_column(Double)
    q10: Mapped[float | None] = mapped_column(Double)
    q50: Mapped[float | None] = mapped_column(Double)
    q90: Mapped[float | None] = mapped_column(Double)

    __table_args__ = (
        CheckConstraint("segment IN ('walk_forward', 'validation', 'test')", name="segment_valid"),
        CheckConstraint("target_date > session_date", name="label_after_cutoff"),
    )
