// Mirrors backend/src/finsight/api/v1/schemas.py. Keep the two in sync.

export type Market = "india" | "usa";
export type Kind = "equity" | "index";
export type ISODate = string; // YYYY-MM-DD, exchange-local session date
export type ISODateTime = string; // UTC timestamp

export interface Coverage {
  bar_count: number;
  first_session: ISODate | null;
  last_session: ISODate | null;
}

export interface Freshness {
  last_session: ISODate | null;
  downloaded_at: ISODateTime | null;
  provider: string | null;
  sessions_behind_note: string | null;
}

export interface Instrument {
  symbol: string;
  market: Market;
  exchange: string;
  currency: string;
  timezone: string;
  kind: Kind;
  coverage: Coverage;
  freshness: Freshness;
}

export interface InstrumentList {
  items: Instrument[];
}

export interface Bar {
  session_date: ISODate;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  adj_close: number | null;
  volume: number | null;
  dividends: number | null;
  stock_splits: number | null;
  snapshot_id: number;
}

export interface SnapshotRef {
  id: number;
  provider: string;
  downloaded_at: ISODateTime;
  raw_path: string;
  raw_sha256: string;
  transform_version: string;
  row_count: number;
}

export interface Page {
  limit: number;
  returned: number;
  has_more: boolean;
  next_start: ISODate | null;
}

export interface MarketData {
  instrument: Instrument;
  price_views: { raw: string; adjusted: string };
  requested: { start: ISODate | null; end: ISODate | null };
  bars: Bar[];
  snapshots: SnapshotRef[];
  page: Page;
  caveats: string[];
}

export interface Ready {
  status: "ready" | "not_ready";
  checks: Record<string, string>;
}

export interface ErrorBody {
  error: {
    code: string;
    message: string;
    details: Record<string, unknown> | null;
    request_id: string | null;
  };
}

export type Segment = "walk_forward" | "validation" | "test";

export interface SegmentMetrics {
  n: number;
  mae: number | null;
  rmse: number | null;
  mae_bps: number | null;
  rmse_bps: number | null;
  directional_accuracy: number | null;
  directional_n?: number;
  actual_up_share?: number;
  coverage_80?: number | null;
  pinball?: Record<string, number>;
  vs_reference?: {
    reference: string;
    p_value: number | null;
    dm_stat: number | null;
    verdict: "better" | "worse" | "no significant difference";
    bootstrap: { rel_mae_change: number; ci_low: number; ci_high: number; level: number };
  };
  conformal?: { coverage_80: number; correction_bps: number; calibration_n: number; mean_width_bps: number };
  conformal_adaptive?: { coverage_80: number; mean_width_bps: number; gamma: number };
}

export interface ForecastRunSummary {
  id: string;
  batch_id: string;
  symbol: string;
  model_name: string;
  model_version: string;
  target: string;
  horizon: number;
  created_at: ISODateTime;
  data_first_session: ISODate;
  data_last_session: ISODate;
  boundaries: { validation_start: ISODate; test_start: ISODate; fold_starts?: ISODate[] };
  test_evaluated: boolean;
  validation: SegmentMetrics;
  walk_forward_mean: SegmentMetrics;
  test: SegmentMetrics | null;
  runtime_ms: number;
  code_version: string;
}

export interface ForecastRunList {
  items: ForecastRunSummary[];
  comparable: boolean;
  label: string;
}

export interface Prediction {
  segment: Segment;
  fold: number | null;
  session_date: ISODate;
  target_date: ISODate;
  y_true: number;
  y_pred: number;
  q10: number | null;
  q50: number | null;
  q90: number | null;
}

export interface ForecastRunDetail extends ForecastRunSummary {
  predictions: Prediction[];
  rows: number;
  warmup_dropped: number;
  purged: number;
  snapshot_ids: number[];
}

export type ModelName = "persistence" | "historical_mean" | "xgboost" | "lstm" | "chronos2" | "xgboost_pooled" | "qwen3_pooled";

export interface ForecastJob {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed";
  request: { symbols: string[]; models: ModelName[] | null; horizon: number };
  progress: string | null;
  batch_id: string | null;
  result: Record<string, { status: string; message: string | null; run_ids: string[] }> | null;
  error: string | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export type StrategyName =
  | "cash" | "buy_and_hold" | "sma_trend" | "vol_target_realized" | "vol_target_model" | "model_direction" | "ppo";

export interface BacktestMetrics {
  sessions: number;
  start: ISODate;
  end: ISODate;
  total_return: number;
  cagr: number | null;
  annual_volatility: number | null;
  sharpe: number | null;
  sharpe_se: number | null;
  sortino: number | null;
  max_drawdown: number;
  avg_exposure: number;
  trades: number;
  annual_turnover: number;
  costs_paid: number;
  costs_pct_of_capital: number;
  dividends_received: number;
  final_equity: number;
  signals_missing: number;
  assumptions: { periods_per_year: number; risk_free_rate: number; returns: string };
}

export interface BacktestSummary {
  id: string;
  batch_id: string;
  symbol: string;
  strategy: StrategyName;
  forecast_run_id: string | null;
  period_start: ISODate;
  period_end: ISODate;
  period_label: string;
  params: { target_vol?: number; forecast_model?: string; intervals?: string; sma_window?: number; vol_window?: number };
  costs: { buy_fee_bps: number; sell_fee_bps: number; slippage_bps: number; note: string };
  config: { initial_capital: number; max_weight: number; rebalance_band: number; fractional_shares: boolean };
  metrics: BacktestMetrics;
  notes: string[];
  code_version: string;
  created_at: ISODateTime;
}

export interface BacktestList {
  items: BacktestSummary[];
  label: string;
}

export interface BacktestPoint {
  session_date: ISODate;
  equity: number;
  cash: number;
  shares: number;
  weight: number;
  close: number;
  drawdown: number;
  trade_shares: number;
  trade_cost: number;
  dividend_cash: number;
}

export interface BacktestDetail extends BacktestSummary {
  points: BacktestPoint[];
}

export interface AssistantStatus {
  provider: string | null;
  model: string | null;
  embedding_model: string | null;
  gemini_key_configured: boolean;
  vector_store: string;
  documents: number;
  vectors: number | null;
}

export interface AssistantClaim {
  text: string;
  kind: "document" | "app_data" | "general" | "unsupported";
  citations: string[];
}

export interface AssistantSource {
  label: string;
  chunk_id: string;
  score: number;
  title: string;
  publisher: string | null;
  url: string | null;
  published_date: ISODate | null;
  page: number | null;
  snippet: string;
  suspicious: boolean;
  source_id: string;
  license_note: string;
  cited: boolean;
}

export interface AssistantResult {
  id: string;
  question: string;
  symbols: string[];
  answer: { summary: string; claims: AssistantClaim[]; evidence_gaps: string[]; caveats: string[] };
  warnings: string[];
  sources: AssistantSource[];
  app_data: { label: string; tool: string; symbol: string; summary: string; as_of: string; cited: boolean }[];
  provider: string;
  model: string;
  embedding_model: string;
  latency_ms: number;
  disclaimer: string;
}

export interface ResearchDocument {
  source_id: string;
  title: string;
  publisher: string | null;
  url: string | null;
  published_date: ISODate | null;
  retrieved_at: ISODateTime;
  license_note: string;
  symbols: string[];
  chunk_count: number;
  embedding_model: string;
  flags: string[];
}

export interface Mover {
  symbol: string;
  name: string;
  close: number;
  change_pct: number | null;
  turnover: number;
  times?: number;
}

export interface MarketReview {
  market: Market;
  session_date: ISODate;
  expected_session: ISODate;
  created_at: ISODateTime;
  verdict: "good" | "check" | "bad";
  sentence: string;
  counts: { listed: number; traded: number; up: number; down: number; flat: number };
  gainers: Mover[];
  losers: Mover[];
  active: Mover[];
  unusual_volume: Mover[];
  checks: { key: string; label: string; status: "ok" | "warn" | "bad"; detail: string; examples: string[] }[];
}

export interface CompanyRow {
  symbol: string;
  ticker: string;
  name: string;
  segment: "main" | "sme" | "fund";
  market: Market;
  currency: string;
  price: number | null;
  change_pct: number | null;
  volume: number | null;
  turnover: number | null;
}

export interface CompanyDetail {
  company: StockOverview;
  note: string | null;
  active: boolean;
  source: string;
  actions: { date: ISODate; type: string; text: string; factor: number }[];
  bars: { session_date: ISODate; close: number }[];
}

export interface MarketStatus {
  market: Market;
  configured: boolean;
  latest_session: ISODate | null;
  expected_session: ISODate;
  companies: number;
  named: number;
  runs: {
    id: number;
    status: "queued" | "running" | "succeeded" | "no_new_data" | "failed";
    requested_by: string;
    created_at: ISODateTime;
    finished_at: ISODateTime | null;
    session_date: ISODate | null;
    received: number | null;
    message: string | null;
  }[];
}

export interface StockOverview {
  source: "models" | "market";
  symbol: string;
  name: string;
  market: Market;
  kind: Kind;
  currency: string;
  as_of: ISODate | null;
  price: number | null;
  change: number | null;
  change_pct: number | null;
  spark: number[];
  year: {
    from: ISODate;
    return_pct: number;
    worst_fall_pct: number;
    day_low_pct: number;
    day_high_pct: number;
    worst_day_pct: number;
    best_day_pct: number;
    low: number;
    high: number;
    volatility_pct: number;
    mood: "calm" | "moderate" | "jumpy";
  } | null;
}

export interface AdminUser {
  id: number;
  email: string;
  name: string | null;
  role: "admin" | "viewer";
  status: "waiting" | "active" | "disabled";
  sign_in: ("google" | "password")[];
  fixed_admin: boolean;
  created_at: ISODateTime;
  last_login_at: ISODateTime | null;
}

export interface AdminOverview {
  uptime_s: number;
  requests: number;
  server_errors: number;
  routes: Record<string, { requests: number; by_status: Record<string, number>; latency_ms?: { p50: number; p95: number; max: number } }>;
  forecast_jobs: Record<string, number>;
  documents: number;
  assistant_queries_24h: number;
  active_sessions: number;
  users: number;
  users_waiting: number;
}
