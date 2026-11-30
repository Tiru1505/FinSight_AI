import { useRef, useState, type KeyboardEvent } from "react";
import { api } from "../api/client";
import type { Bar, StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { AssistantPanel } from "../components/AssistantPanel";
import { PriceChart } from "../components/PriceChart";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { daysSince, formatMoney, formatPrice, formatSession, monthsBefore, pctChange, signedPct } from "../format";
import { Predictable } from "./Predictable";
import { WhatIf } from "./WhatIf";

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "predict", label: "Can it be predicted?" },
  { id: "whatif", label: "What if I invested?" },
  { id: "ask", label: "Ask a question" },
] as const;
type TabId = (typeof TABS)[number]["id"];

const RANGES = [
  { id: "1 month", months: 1 }, { id: "6 months", months: 6 }, { id: "1 year", months: 12 },
  { id: "5 years", months: 60 }, { id: "All", months: null },
] as const;

const MOOD = {
  calm: { label: "Calm", text: "Smaller swings than most single stocks." },
  moderate: { label: "Moderate", text: "Ordinary swings. Expect ups and downs." },
  jumpy: { label: "Jumpy", text: "Big swings. Large gains and losses are both common." },
} as const;

export function PriceCard({ stock, bars: all }: { stock: StockOverview; bars?: Bar[] }) {
  const [range, setRange] = useState<(typeof RANGES)[number]["id"]>("1 year");
  const months = RANGES.find((r) => r.id === range)!.months;
  const start = stock.as_of && months ? monthsBefore(stock.as_of, months) : undefined;
  // With `all`, the prices are already here; otherwise they're loaded for the chosen range.
  const [state, reload] = useApi((s) => (all ? Promise.resolve(null) : api.marketData(stock.symbol, { start, limit: 5000 }, s)),
    [stock.symbol, start, all]);
  const bars = all ? all.filter((b) => !start || b.session_date >= start) : state.status === "success" && state.data ? state.data.bars : [];
  const moved = pctChange(bars.find((b) => b.close != null)?.close, [...bars].reverse().find((b) => b.close != null)?.close);
  // The API returns the oldest rows first, so a truncated page would show the wrong years.
  const cut = !all && state.status === "success" && !!state.data?.page.has_more;
  const ranges = all ? RANGES.filter((r) => r.months && r.months <= 12) : RANGES;
  const ready = !!all || state.status === "success";
  return (
      <section className="card" aria-label="Price chart">
        <div className="card-head">
          <div className="segmented" role="group" aria-label="Time range">
            {ranges.map((r) => <button key={r.id} className={range === r.id ? "active" : ""} aria-pressed={range === r.id}
              onClick={() => setRange(r.id)}>{r.id}</button>)}
          </div>
          {moved != null && !cut && bars.length > 1 && <span className={moved >= 0 ? "up" : "down"}><strong>{signedPct(moved)}</strong>
            <span className="muted"> {range === "All" ? "since the start" : `in ${range}`}</span></span>}
        </div>
        {!all && state.status === "loading" && <div className="chart chart-user"><Loading label="Loading chart…" /></div>}
        {!all && state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
        {ready && (bars.length
          ? <PriceChart bars={bars} view="close" showVolume={false} label={`${stock.name} price, ${range}`} />
          : <EmptyState title="No prices in this period">Pick a longer period.</EmptyState>)}
        {cut && <p className="muted small">Only the earliest {bars.length.toLocaleString()} days are shown.</p>}
      </section>
  );
}

export function YearFacts({ stock }: { stock: StockOverview }) {
  const y = stock.year;
  if (!y) return null;
  return (
        <section aria-labelledby="year-title">
          <h2 id="year-title" className="section-title">The last 12 months in plain words</h2>
          <div className="fact-grid">
            <div className="card fact"><h3>How it did</h3>
              <p className={`big ${y.return_pct >= 0 ? "up" : "down"}`}>{signedPct(y.return_pct)}</p>
              <p>{formatMoney(10000, stock.currency)} would have become <strong>{formatMoney(10000 * (1 + y.return_pct / 100), stock.currency)}</strong>
                {stock.source === "market" ? ", before dividends." : stock.kind === "equity" ? ", counting dividends. The chart shows the price alone." : "."}</p></div>
            <div className="card fact"><h3>How bumpy it is</h3>
              <p className="big">{MOOD[y.mood].label}</p>
              <p>{MOOD[y.mood].text} On 8 days out of 10 it moved between <strong>{signedPct(y.day_low_pct, 1)}</strong> and <strong>{signedPct(y.day_high_pct, 1)}</strong>.</p></div>
            <div className="card fact"><h3>Biggest drop</h3>
              <p className="big down">{signedPct(y.worst_fall_pct)}</p>
              <p>The largest fall from a high point. The worst single day was <strong>{signedPct(y.worst_day_pct, 1)}</strong>.</p></div>
            <div className="card fact"><h3>Price range</h3>
              <p className="big">{y.high > y.low ? `${Math.round(((stock.price! - y.low) / (y.high - y.low)) * 100)}%` : "n/a"}</p>
              <p>of the way from the year's low to its high.</p>
              <div className="range-bar" aria-hidden="true"><span style={{ left: `${y.high > y.low ? ((stock.price! - y.low) / (y.high - y.low)) * 100 : 50}%` }} /></div>
              <p className="range-ends small muted"><span>Low {formatPrice(y.low, stock.currency)}</span><span>High {formatPrice(y.high, stock.currency)}</span></p></div>
          </div>
          <p className="muted small">These describe the past. They don't tell you what happens next.</p>
        </section>
  );
}

export function StockHead({ stock }: { stock: StockOverview }) {
  const age = daysSince(stock.as_of);
  const up = (stock.change ?? 0) >= 0;
  return (
      <div className="stock-head">
        <div><h1>{stock.name}</h1>
          <p className="muted">{stock.symbol.replace(/^(IN|US):/, "")} · {stock.kind === "index" ? "Market index" : "Company"} · {stock.market === "india" ? "India" : "United States"}</p></div>
        <div className="price-now">
          <span className="price">{stock.price == null ? "No price yet" : formatPrice(stock.price, stock.currency)}</span>
          {stock.change_pct != null && <span className={up ? "up" : "down"}>{up ? "▲" : "▼"} {signedPct(stock.change_pct)} on the last day</span>}
          <span className="muted small">Close on {formatSession(stock.as_of)}{age != null && age > 4 ? ` · ${age} days old` : ""}</span>
        </div>
      </div>
  );
}

export function StockPage({ stock }: { stock: StockOverview }) {
  const [tab, setTab] = useState<TabId>("overview");
  const tabs = useRef<HTMLDivElement>(null);

  const onKey = (e: KeyboardEvent) => {
    const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const i = (TABS.findIndex((t) => t.id === tab) + step + TABS.length) % TABS.length;
    setTab(TABS[i]!.id);
    (tabs.current?.children[i] as HTMLElement | undefined)?.focus();
  };

  if (stock.price == null) {
    return <EmptyState title={`No prices for ${stock.name} yet`}>An admin needs to load the data for this stock.</EmptyState>;
  }
  return (
    <>
      <StockHead stock={stock} />
      <div className="tabs" role="tablist" aria-label={`${stock.name} sections`} ref={tabs} onKeyDown={onKey}>
        {TABS.map((t) => <button key={t.id} role="tab" id={`tab-${t.id}`} aria-selected={tab === t.id} aria-controls="tab-panel"
          tabIndex={tab === t.id ? 0 : -1} onClick={() => setTab(t.id)}>{t.label}</button>)}
      </div>
      <div role="tabpanel" id="tab-panel" aria-labelledby={`tab-${tab}`} className="tab-panel">
        {tab === "overview" && <><PriceCard stock={stock} /><YearFacts stock={stock} /></>}
        {tab === "predict" && <Predictable stock={stock} />}
        {tab === "whatif" && <WhatIf stock={stock} />}
        {tab === "ask" && <AssistantPanel symbol={stock.symbol} name={stock.name} simple />}
      </div>
    </>
  );
}
