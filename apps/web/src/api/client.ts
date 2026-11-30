import type {
  AdminOverview, AdminUser, AssistantResult, CompanyDetail, CompanyRow, MarketReview, MarketStatus, AssistantStatus, BacktestDetail, BacktestList, ErrorBody, ForecastJob, ForecastRunDetail,
  ForecastRunList, InstrumentList, Market, MarketData, ModelName, Ready, ResearchDocument, Segment,
  StockOverview,
} from "./types";

/** An API failure with the backend's error code, or a network/parse failure. */
export class ApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly code: string,
    message: string,
    public readonly requestId: string | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function isErrorBody(x: unknown): x is ErrorBody {
  return typeof x === "object" && x !== null && "error" in x &&
    typeof (x as ErrorBody).error?.code === "string";
}

async function request<T>(path: string, signal?: AbortSignal, okStatuses: number[] = [],
  init: { method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"; body?: unknown } = {}): Promise<T> {
  let res: Response;
  const isForm = init.body instanceof FormData;  // multipart: let the browser set the boundary
  try {
    res = await fetch(path, {
      signal,
      method: init.method ?? "GET",
      headers: { Accept: "application/json", ...(init.body && !isForm ? { "Content-Type": "application/json" } : {}) },
      body: init.body ? (isForm ? (init.body as FormData) : JSON.stringify(init.body)) : undefined,
    });
  } catch (err) {
    if ((err as Error).name === "AbortError") throw err;
    throw new ApiError(0, "network_error", "Could not reach the FinSight API. Is the backend running on port 8000?");
  }
  let body: unknown = null;
  try {
    body = await res.json();
  } catch {
    /* non-JSON body handled below */
  }
  if (res.ok || okStatuses.includes(res.status)) return body as T;
  if (isErrorBody(body)) {
    if (res.status === 401 && body.error.code === "unauthorized") {
      // Session missing or expired: let the app show the sign-in screen.
      window.dispatchEvent(new CustomEvent("finsight:unauthorized"));
    }
    throw new ApiError(res.status, body.error.code, body.error.message, body.error.request_id);
  }
  if ([502, 503, 504].includes(res.status)) {
    // No JSON error body: the dev proxy couldn't reach FastAPI at all.
    throw new ApiError(res.status, "api_unreachable",
      "The FinSight API is not reachable. Start it on port 8000 (see README) and try again.");
  }
  throw new ApiError(res.status, "http_error", `Unexpected response (HTTP ${res.status}).`);
}

export interface Me {
  auth: "required" | "disabled";
  google_url: string | null;
  user: { email: string; name: string | null; role: "admin" | "viewer"; kind: string } | null;
}

export const api = {
  ready: (signal?: AbortSignal) => request<Ready>("/ready", signal, [503]),

  me: (signal?: AbortSignal) => request<Me>("/api/v1/auth/me", signal),

  login: (email: string, password: string) =>
    request<{ email: string; role: string }>("/api/v1/auth/login", undefined, [], {
      method: "POST", body: { email, password },
    }),

  logout: () => request<{ signed_out: boolean }>("/api/v1/auth/logout", undefined, [], { method: "POST" }),

  overview: (local: string[] = [], signal?: AbortSignal) =>
    request<{ items: StockOverview[] }>(`/api/v1/overview${local.length ? `?local=${local.map(encodeURIComponent).join(",")}` : ""}`, signal),

  marketReview: (market: Market, signal?: AbortSignal) =>
    request<MarketReview | null>(`/api/v1/market/review?market=${market}`, signal),

  companies: (o: { market: Market; q?: string; sort?: string; page?: number; size?: number }, signal?: AbortSignal) => {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(o)) if (v !== undefined && v !== "") q.set(k, String(v));
    return request<{ items: CompanyRow[]; total: number; page: number; size: number; session_date: string | null }>(
      `/api/v1/market/companies?${q}`, signal);
  },

  company: (key: string, signal?: AbortSignal) =>
    request<CompanyDetail>(`/api/v1/market/company?key=${encodeURIComponent(key)}`, signal),

  marketStatus: (signal?: AbortSignal) => request<{ markets: MarketStatus[]; next_run: string }>("/api/v1/market/status", signal),

  fetchMarket: (market: Market) =>
    request<{ id: number }>("/api/v1/market/fetch", undefined, [], { method: "POST", body: { market } }),

  watchlist: (signal?: AbortSignal) =>
    request<{ symbols: string[]; saved_to_account: boolean }>("/api/v1/watchlist", signal),

  saveWatchlist: (symbols: string[]) =>
    request<{ symbols: string[] }>("/api/v1/watchlist", undefined, [], { method: "PUT", body: { symbols } }),

  adminOverview: (signal?: AbortSignal) => request<AdminOverview>("/api/v1/admin/overview", signal),

  adminUsers: (signal?: AbortSignal) =>
    request<{ items: AdminUser[]; signup: "approval" | "open" | "closed"; google_enabled: boolean }>("/api/v1/admin/users", signal),

  updateUser: (id: number, patch: { status?: "active" | "disabled"; role?: "admin" | "viewer" }) =>
    request<AdminUser>(`/api/v1/admin/users/${id}`, undefined, [], { method: "PATCH", body: patch }),

  instruments: (market?: Market, signal?: AbortSignal) =>
    request<InstrumentList>(`/api/v1/instruments${market ? `?market=${market}` : ""}`, signal),

  marketData: (symbol: string, opts: { start?: string; end?: string; limit?: number } = {}, signal?: AbortSignal) => {
    const q = new URLSearchParams();
    if (opts.start) q.set("start", opts.start);
    if (opts.end) q.set("end", opts.end);
    if (opts.limit) q.set("limit", String(opts.limit));
    const qs = q.toString();
    return request<MarketData>(`/api/v1/market-data/${encodeURIComponent(symbol)}${qs ? `?${qs}` : ""}`, signal);
  },

  forecasts: (symbol: string, signal?: AbortSignal) =>
    request<ForecastRunList>(`/api/v1/forecasts?symbol=${encodeURIComponent(symbol)}`, signal),

  forecastRun: (runId: string, segment?: Segment, signal?: AbortSignal) =>
    request<ForecastRunDetail>(`/api/v1/forecasts/${encodeURIComponent(runId)}${segment ? `?segment=${segment}` : ""}`, signal),

  createForecastJob: (symbols: string[], models?: ModelName[]) =>
    request<ForecastJob>("/api/v1/forecasts", undefined, [], { method: "POST", body: { symbols, models } }),

  forecastJob: (jobId: string, signal?: AbortSignal) =>
    request<ForecastJob>(`/api/v1/forecast-jobs/${encodeURIComponent(jobId)}`, signal),

  backtests: (symbol: string, signal?: AbortSignal) =>
    request<BacktestList>(`/api/v1/backtests?symbol=${encodeURIComponent(symbol)}`, signal),

  backtest: (runId: string, signal?: AbortSignal) =>
    request<BacktestDetail>(`/api/v1/backtests/${encodeURIComponent(runId)}`, signal),

  runBacktest: (symbol: string, forecastModel: string, targetVol: number) =>
    request<BacktestList>("/api/v1/backtests", undefined, [], {
      method: "POST", body: { symbol, forecast_model: forecastModel, target_vol: targetVol },
    }),

  backtestCsvUrl: (runId: string) => `/api/v1/backtests/${encodeURIComponent(runId)}/csv`,

  assistantStatus: (signal?: AbortSignal) => request<AssistantStatus>("/api/v1/assistant/status", signal),

  ask: (question: string, symbols: string[]) =>
    request<AssistantResult>("/api/v1/assistant/query", undefined, [], { method: "POST", body: { question, symbols } }),

  documents: (symbol?: string, signal?: AbortSignal) =>
    request<{ items: ResearchDocument[] }>(`/api/v1/documents${symbol ? `?symbol=${encodeURIComponent(symbol)}` : ""}`, signal),

  uploadDocument: (form: FormData) =>
    request<ResearchDocument>("/api/v1/documents", undefined, [], { method: "POST", body: form }),

  deleteDocument: (sourceId: string) =>
    request<{ deleted: string }>(`/api/v1/documents/${encodeURIComponent(sourceId)}`, undefined, [], { method: "DELETE" }),
};
