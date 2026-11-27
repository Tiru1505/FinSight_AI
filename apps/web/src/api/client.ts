import type {
  BacktestDetail, BacktestList, ErrorBody, ForecastJob, ForecastRunDetail, ForecastRunList, InstrumentList, Market,
  MarketData, ModelName, Ready, Replay, Segment,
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
  init: { method?: "GET" | "POST"; body?: unknown } = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      signal,
      method: init.method ?? "GET",
      headers: { Accept: "application/json", ...(init.body ? { "Content-Type": "application/json" } : {}) },
      body: init.body ? JSON.stringify(init.body) : undefined,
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
    throw new ApiError(res.status, body.error.code, body.error.message, body.error.request_id);
  }
  if ([502, 503, 504].includes(res.status)) {
    // No JSON error body: the dev proxy couldn't reach FastAPI at all.
    throw new ApiError(res.status, "api_unreachable",
      "The FinSight API is not reachable. Start it on port 8000 (see README) and try again.");
  }
  throw new ApiError(res.status, "http_error", `Unexpected response (HTTP ${res.status}).`);
}

export const api = {
  ready: (signal?: AbortSignal) => request<Ready>("/ready", signal, [503]),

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

  replay: (symbol: string, month?: string, signal?: AbortSignal) =>
    request<Replay | null>(`/api/v1/replays?symbol=${encodeURIComponent(symbol)}${month ? `&month=${month}` : ""}`, signal),

  runReplay: (symbol: string, month: string, cutoff?: string) =>
    request<Replay>("/api/v1/replays", undefined, [], {
      method: "POST", body: { symbol, month, ...(cutoff ? { cutoff } : {}) },
    }),
};
