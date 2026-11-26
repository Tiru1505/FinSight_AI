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
