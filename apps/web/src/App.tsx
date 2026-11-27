import { useEffect, useMemo, useState } from "react";
import { api } from "./api/client";
import { UserMenu } from "./auth";
import type { Instrument, Market, MarketData } from "./api/types";
import { useApi } from "./api/useApi";
import { AssistantPanel } from "./components/AssistantPanel";
import { BacktestPanel } from "./components/BacktestPanel";
import { ForecastPanel } from "./components/ForecastPanel";
import { InstrumentPicker } from "./components/InstrumentPicker";
import { PriceChart, type PriceView } from "./components/PriceChart";
import { ProvenancePanel } from "./components/ProvenancePanel";
import { EmptyState, ErrorState, Loading } from "./components/States";
import { formatNumber, formatPrice, formatSession, monthsBefore, pctChange } from "./format";

const RANGES = [
  { id: "1M", months: 1 },
  { id: "6M", months: 6 },
  { id: "1Y", months: 12 },
  { id: "3Y", months: 36 },
  { id: "All", months: null },
] as const;
type RangeId = (typeof RANGES)[number]["id"];

function StatusBadge() {
  const [state] = useApi((s) => api.ready(s), []);
  if (state.status === "loading") return <span className="badge">Checking API…</span>;
  if (state.status === "error") return <span className="badge bad" title={state.error.message}>API offline</span>;
  const ok = state.data.status === "ready";
  const detail = Object.entries(state.data.checks).map(([k, v]) => `${k}: ${v}`).join(" · ");
  return <span className={`badge ${ok ? "good" : "bad"}`} title={detail}>{ok ? "API ready" : "API not ready"}</span>;
}

function Summary({ data, bars }: { data: MarketData; bars: MarketData["bars"] }) {
  const inst = data.instrument;
  const last = bars.at(-1);
  const first = bars[0];
  const change = pctChange(first?.adj_close, last?.adj_close);
  return (
    <div className="summary">
      <div>
        <h1>{inst.symbol}</h1>
        <p className="muted">{inst.exchange} · {inst.currency} · {inst.kind} · sessions in {inst.timezone}</p>
      </div>
      <dl className="kpis">
        <div><dt>Close ({formatSession(last?.session_date)})</dt><dd>{formatPrice(last?.close, inst.currency)}</dd></div>
        <div><dt>Adjusted change over range</dt>
          <dd className={change == null ? "" : change >= 0 ? "up" : "down"}>
            {change == null ? "n/a" : `${change >= 0 ? "+" : ""}${change.toFixed(2)}%`}
          </dd></div>
        <div><dt>Sessions shown</dt><dd>{bars.length.toLocaleString()}</dd></div>
        <div><dt>Volume ({formatSession(last?.session_date)})</dt><dd>{inst.kind === "index" ? "unreliable" : formatNumber(last?.volume)}</dd></div>
      </dl>
    </div>
  );
}

function Detail({ instrument }: { instrument: Instrument }) {
  const [range, setRange] = useState<RangeId>("1Y");
  const [view, setView] = useState<PriceView>("raw");
  const last = instrument.coverage.last_session;
  const months = RANGES.find((r) => r.id === range)!.months;
  const start = last && months ? monthsBefore(last, months) : undefined;

  const [state, reload] = useApi((s) => api.marketData(instrument.symbol, { start, limit: 5000 }, s),
    [instrument.symbol, start]);

  if (instrument.coverage.bar_count === 0) {
    return (
      <EmptyState title={`No stored bars for ${instrument.symbol}`}>
        Download and import it first:
        <pre>{`finsight-download --symbols ${instrument.symbol}\nfinsight-import --symbols ${instrument.symbol}`}</pre>
      </EmptyState>
    );
  }

  return (
    <>
      <div className="toolbar">
        <div className="segmented" role="group" aria-label="Date range">
          {RANGES.map((r) => (
            <button key={r.id} className={range === r.id ? "active" : ""} aria-pressed={range === r.id}
              onClick={() => setRange(r.id)}>{r.id}</button>
          ))}
        </div>
        <div className="segmented" role="group" aria-label="Price view">
          <button className={view === "raw" ? "active" : ""} aria-pressed={view === "raw"} onClick={() => setView("raw")}>
            OHLC
          </button>
          <button className={view === "adjusted" ? "active" : ""} aria-pressed={view === "adjusted"} onClick={() => setView("adjusted")}>
            Adjusted close
          </button>
        </div>
      </div>

      {state.status === "loading" && <Loading label={`Loading ${instrument.symbol}…`} />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
      {state.status === "success" && (state.data.bars.length === 0 ? (
        <EmptyState title="No sessions in this range">Pick a longer range.</EmptyState>
      ) : (
        <>
          <Summary data={state.data} bars={state.data.bars} />
          <section className="card chart-card">
            <div className="chart-head">
              <span className="view-label">{view === "raw" ? "OHLC (split-adjusted, not dividend-adjusted)" : "Adjusted close"}</span>
              <span className="muted small">{view === "raw" ? state.data.price_views.raw : state.data.price_views.adjusted}</span>
            </div>
            <PriceChart bars={state.data.bars} view={view} showVolume={instrument.kind === "equity"}
              label={`${instrument.symbol} ${view === "raw" ? "candlestick" : "adjusted close"} chart, ${state.data.bars.length} sessions`} />
            {state.data.page.has_more && (
              <p className="muted small">Showing the first {state.data.page.returned} sessions; more exist from {state.data.page.next_start}.</p>
            )}
          </section>
          <ForecastPanel symbol={instrument.symbol} />
          <BacktestPanel symbol={instrument.symbol} />
          <AssistantPanel symbol={instrument.symbol} />
          <ProvenancePanel data={state.data} />
        </>
      ))}
    </>
  );
}

export default function App() {
  const [market, setMarket] = useState<Market>("india");
  const [selected, setSelected] = useState<string | null>(null);
  const [state, reload] = useApi((s) => api.instruments(undefined, s), []);

  const instruments = useMemo(() => (state.status === "success" ? state.data.items : []), [state]);
  useEffect(() => {
    const inMarket = instruments.filter((i) => i.market === market);
    if (inMarket.length && !inMarket.some((i) => i.symbol === selected)) {
      setSelected((inMarket.find((i) => i.coverage.bar_count > 0) ?? inMarket[0]!).symbol);
    }
  }, [instruments, market, selected]);
  const current = instruments.find((i) => i.symbol === selected) ?? null;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <img src="/favicon.svg" alt="" width={22} height={22} />
          <span>FinSight AI</span>
        </div>
        <span className="topbar-right"><StatusBadge /><UserMenu /></span>
      </header>
      <p className="disclaimer" role="note">
        Educational research and paper trading only. Not financial advice. Data may be delayed or revised.
      </p>
      <div className="layout">
        <aside>
          {state.status === "loading" && <Loading label="Loading instruments…" />}
          {state.status === "error" && <ErrorState error={state.error} onRetry={reload} title="Couldn't load instruments" />}
          {state.status === "success" && (
            <InstrumentPicker instruments={instruments} market={market} selected={selected}
              onMarket={setMarket} onSelect={setSelected} />
          )}
        </aside>
        <main>
          {current ? <Detail key={current.symbol} instrument={current} /> :
            state.status === "success" && <EmptyState title="No instruments configured">Check the backend configuration.</EmptyState>}
        </main>
      </div>
    </div>
  );
}
