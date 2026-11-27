"""Pydantic response schemas for /api/v1. Mirrored in apps/web/src/api/types.ts."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field


class Coverage(BaseModel):
    bar_count: int
    first_session: date | None
    last_session: date | None


class Freshness(BaseModel):
    last_session: date | None = Field(description="Latest exchange-local session stored")
    downloaded_at: datetime | None = Field(description="UTC time of the newest snapshot supplying bars")
    provider: str | None
    sessions_behind_note: str | None = Field(
        description="Human hint about staleness; calendar days since last_session")


class InstrumentOut(BaseModel):
    symbol: str
    market: Literal["india", "usa"]
    exchange: str
    currency: str
    timezone: str
    kind: Literal["equity", "index"]
    coverage: Coverage
    freshness: Freshness


class InstrumentList(BaseModel):
    items: list[InstrumentOut]


class Bar(BaseModel):
    session_date: date
    open: float | None
    high: float | None
    low: float | None
    close: float | None
    adj_close: float | None
    volume: int | None
    dividends: float | None
    stock_splits: float | None
    snapshot_id: int


class SnapshotRef(BaseModel):
    id: int
    provider: str
    downloaded_at: datetime
    raw_path: str
    raw_sha256: str
    transform_version: str
    row_count: int


class Page(BaseModel):
    limit: int
    returned: int
    has_more: bool
    next_start: date | None = Field(description="Pass as `start` to fetch the next page")


class MarketData(BaseModel):
    instrument: InstrumentOut
    price_views: dict[str, str]
    requested: dict[str, date | None]
    bars: list[Bar]
    snapshots: list[SnapshotRef] = Field(description="Snapshots that supplied the returned bars")
    page: Page
    caveats: list[str]


class Health(BaseModel):
    status: Literal["ok"]


class Ready(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: dict[str, str]


class ForecastRunSummary(BaseModel):
    id: str
    batch_id: str
    symbol: str
    model_name: str
    model_version: str
    target: str
    horizon: int
    created_at: datetime
    data_first_session: date
    data_last_session: date
    boundaries: dict
    test_evaluated: bool
    validation: dict = Field(description="Validation-segment metrics")
    walk_forward_mean: dict
    test: dict | None = Field(description="Only present after an explicit --evaluate-test run")
    runtime_ms: float
    code_version: str


class ForecastRunList(BaseModel):
    items: list[ForecastRunSummary]
    comparable: bool = Field(True, description="False if runs differ in target, data window or split boundaries")
    label: str = "Research estimates. Forecast error metrics are not profitability."


class PredictionOut(BaseModel):
    segment: Literal["walk_forward", "validation", "test"]
    fold: int | None
    session_date: date
    target_date: date
    y_true: float
    y_pred: float
    q10: float | None
    q50: float | None
    q90: float | None


class ForecastRunDetail(ForecastRunSummary):
    feature_config: dict
    split_config: dict
    params: dict
    metrics: dict
    snapshot_ids: list[int]
    rows: int
    warmup_dropped: int
    purged: int
    hardware: dict
    predictions: list[PredictionOut]


ModelName = Literal["persistence", "historical_mean", "xgboost", "lstm", "chronos2", "xgboost_pooled"]


class ForecastJobRequest(BaseModel):
    """What the browser may ask for. Deliberately narrow: configured symbols, known models,
    a small horizon. The sealed test set cannot be opened from the API."""

    symbols: list[str] = Field(min_length=1, max_length=8)
    models: list[ModelName] | None = Field(
        default=None, description="Default: persistence, historical_mean, xgboost, lstm (chronos2 only when listed)")
    horizon: int = Field(default=1, ge=1, le=5)


class ForecastJobOut(BaseModel):
    id: str
    status: Literal["queued", "running", "succeeded", "failed"]
    request: dict
    progress: str | None
    batch_id: str | None
    result: dict | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


StrategyName = Literal["cash", "buy_and_hold", "sma_trend", "vol_target_realized", "vol_target_model",
                       "model_direction", "ppo"]


class BacktestRequest(BaseModel):
    """Runs over the forecast run's validation period only (the test set stays sealed)."""

    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[\^A-Za-z0-9.\-]+$")
    forecast_model: Literal["chronos2", "xgboost_pooled", "xgboost", "lstm", "historical_mean"] = "chronos2"
    target_vol: float = Field(0.15, ge=0.02, le=0.6, description="annualised volatility target")
    rebalance_band: float = Field(0.05, ge=0.0, le=0.3)


class BacktestSummary(BaseModel):
    id: str
    batch_id: str
    symbol: str
    strategy: StrategyName
    forecast_run_id: str | None
    period_start: date
    period_end: date
    period_label: str
    params: dict
    costs: dict
    config: dict
    metrics: dict
    notes: list[str]
    code_version: str
    created_at: datetime


class BacktestList(BaseModel):
    items: list[BacktestSummary]
    label: str = ("Paper-trading research on past data with illustrative costs. "
                  "Past backtest results do not establish future returns. Not financial advice.")


class BacktestPointOut(BaseModel):
    session_date: date
    equity: float
    cash: float
    shares: float
    weight: float
    close: float
    drawdown: float
    trade_shares: float
    trade_cost: float
    dividend_cash: float


class BacktestDetail(BacktestSummary):
    points: list[BacktestPointOut]


class ReplayRequest(BaseModel):
    symbol: str = Field(min_length=1, max_length=32, pattern=r"^[\^A-Za-z0-9.\-]+$")
    month: str = Field(pattern=r"^(19|20)\d{2}-(0[1-9]|1[0-2])$", description="target month, YYYY-MM")
    cutoff: date | None = Field(None, description="default: last session before the month")
    models: list[Literal["random_walk", "chronos2"]] | None = None


class ReplayPointOut(BaseModel):
    session_date: date
    q10: float
    q50: float
    q90: float
    actual: float | None


class ReplayModelRun(BaseModel):
    id: str
    model: str
    params: dict
    scores: dict | None
    points: list[ReplayPointOut]


class ReplayOut(BaseModel):
    symbol: str
    month: str
    cutoff: date
    cutoff_price: float
    touches_test_period: bool
    test_period_start: date | None
    history: list[dict] = Field(description="adj_close for sessions up to the cutoff (for context)")
    runs: list[ReplayModelRun]
    label: str = ("Forecasts use only data up to the cutoff. Prices are adjusted closes. "
                  "One month is an anecdote, not evidence of skill.")
