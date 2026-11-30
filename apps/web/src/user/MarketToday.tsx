import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Market, Mover } from "../api/types";
import { useApi } from "../api/useApi";
import { useAuth } from "../auth";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { formatPrice, formatSession, formatTurnover, signedPct } from "../format";
import { Link } from "../router";

const VERDICT = {
  good: { cls: "pill-active", text: "Data looks good" },
  check: { cls: "pill-waiting", text: "Mostly fine, some items to check" },
  bad: { cls: "pill-bad", text: "Data has problems today" },
} as const;

const LISTS = [
  { id: "gainers", label: "Biggest rises" },
  { id: "losers", label: "Biggest falls" },
  { id: "active", label: "Most traded" },
  { id: "unusual_volume", label: "Unusually busy" },
] as const;

export const stockHref = (symbol: string) => `/stock/${encodeURIComponent(symbol)}`;

function Movers({ rows, market }: { rows: Mover[]; market: Market }) {
  const cur = market === "india" ? "INR" : "USD";
  if (!rows.length) return <p className="muted">Nothing to show. This needs a couple of weeks of daily data.</p>;
  return (
    <ol className="movers">
      {rows.map((m) => (
        <li key={m.symbol}>
          <Link to={stockHref(`${market === "india" ? "IN" : "US"}:${m.symbol}`)}>
            <span><strong>{m.name}</strong>{m.times && <span className="muted small"> · {m.times.toFixed(0)} times its usual volume</span>}</span>
            <span className="muted">{formatPrice(m.close, cur)}</span>
            <span className={(m.change_pct ?? 0) >= 0 ? "up" : "down"}>{m.change_pct == null ? "n/a" : signedPct(m.change_pct)}</span>
          </Link>
        </li>
      ))}
    </ol>
  );
}

function AllCompanies({ market }: { market: Market }) {
  const [text, setText] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<"turnover" | "change" | "fall" | "name">("turnover");
  const [page, setPage] = useState(1);
  useEffect(() => { const t = window.setTimeout(() => { setQ(text); setPage(1); }, 250); return () => window.clearTimeout(t); }, [text]);
  const [state, reload] = useApi((s) => api.companies({ market, q, sort, page }, s), [market, q, sort, page]);
  const data = state.status === "success" ? state.data : null;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.size)) : 1;
  return (
    <section className="card" aria-labelledby="all-title">
      <h2 id="all-title">Find any company</h2>
      <div className="find-row">
        <label className="sr-only" htmlFor="find">Search companies</label>
        <input id="find" className="field" type="search" value={text} maxLength={64} placeholder="Search by name or symbol, e.g. SBIN"
          onChange={(e) => setText(e.target.value)} />
        <label className="sr-only" htmlFor="sort">Sort by</label>
        <select id="sort" className="field" value={sort} onChange={(e) => { setSort(e.target.value as typeof sort); setPage(1); }}>
          <option value="turnover">Most traded</option><option value="change">Biggest rise</option>
          <option value="fall">Biggest fall</option><option value="name">A to Z</option>
        </select>
      </div>
      {state.status === "loading" && <Loading label="Searching…" />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
      {data && (data.items.length === 0 ? <EmptyState title={`Nothing matches “${q}”`}>Try the stock's short symbol, for example TATAPOWER.</EmptyState> : (
        <>
          <p className="muted small" aria-live="polite">{data.total.toLocaleString()} found</p>
          <ol className="movers">
            {data.items.map((c) => (
              <li key={c.symbol}><Link to={stockHref(c.symbol)}>
                <span><strong>{c.name}</strong>
                  <span className="muted small">{c.name !== c.ticker ? ` · ${c.ticker}` : ""}{c.segment === "sme" ? " · small company" : c.segment === "fund" ? " · fund" : ""}
                    {c.turnover ? ` · ${formatTurnover(c.turnover, c.currency)} traded` : ""}</span></span>
                <span className="muted">{c.price == null ? "Not traded" : formatPrice(c.price, c.currency)}</span>
                <span className={(c.change_pct ?? 0) >= 0 ? "up" : "down"}>{c.change_pct == null ? "" : signedPct(c.change_pct)}</span>
              </Link></li>
            ))}
          </ol>
          {pages > 1 && <div className="pager">
            <button className="btn-quiet" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
            <span className="muted">Page {page} of {pages.toLocaleString()}</span>
            <button className="btn-quiet" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
          </div>}
        </>
      ))}
    </section>
  );
}

export function MarketToday() {
  const { isAdmin } = useAuth();
  const [market, setMarket] = useState<Market>("india");
  const [list, setList] = useState<(typeof LISTS)[number]["id"]>("gainers");
  const [state, reload] = useApi((s) => api.marketReview(market, s), [market]);
  const r = state.status === "success" ? state.data : null;
  const total = r ? r.counts.up + r.counts.down + r.counts.flat || 1 : 1;

  return (
    <main className="market">
      <div className="stock-head">
        <div><h1>Market today</h1><p className="muted">{market === "india" ? "Every company on India's NSE" : "Every US-listed company"}, updated automatically each trading day.</p></div>
        {isAdmin && <div className="segmented" role="group" aria-label="Market">
          {(["india", "usa"] as const).map((m) => <button key={m} className={m === market ? "active" : ""} aria-pressed={m === market}
            onClick={() => setMarket(m)}>{m === "india" ? "India" : "US (admins only)"}</button>)}</div>}
      </div>
      {state.status === "loading" && <Loading label="Loading today's market…" />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
      {state.status === "success" && !r && <EmptyState title="No daily data yet">
        {market === "usa" ? "Add your own MASSIVE_API_KEY on the server to turn on the US feed." : "It will appear after the first daily fetch."}</EmptyState>}
      {r && (
        <>
          <section className="card answer-card">
            <div className="card-head"><p className="eyebrow">{formatSession(r.session_date)}</p>
              <span className={`pill ${VERDICT[r.verdict].cls}`}>{VERDICT[r.verdict].text}</span></div>
            <h2>{r.sentence}</h2>
            <div className="breadth" aria-hidden="true">
              <span className="b-up" style={{ width: `${(r.counts.up / total) * 100}%` }} /><span className="b-flat" style={{ width: `${(r.counts.flat / total) * 100}%` }} />
              <span className="b-down" style={{ width: `${(r.counts.down / total) * 100}%` }} /></div>
            <p className="range-ends small"><span className="up">{r.counts.up.toLocaleString()} rose</span><span className="muted">{r.counts.flat.toLocaleString()} unchanged</span>
              <span className="down">{r.counts.down.toLocaleString()} fell</span></p>
            {r.session_date < r.expected_session && <p className="notice notice-warn">Newer prices should be available but haven't arrived yet. It may be a market holiday.</p>}
            <details className="more"><summary>How this day's data was checked</summary>
              <ul className="check-list">{r.checks.map((c) => <li key={c.key}><span className={`pill ${c.status === "ok" ? "pill-active" : c.status === "warn" ? "pill-waiting" : "pill-bad"}`}>
                {c.status === "ok" ? "OK" : c.status === "warn" ? "Check" : "Problem"}</span><span><strong>{c.label}.</strong> {c.detail}
                {c.examples.length > 0 && <span className="muted small block">{c.examples.join(", ")}</span>}</span></li>)}</ul></details>
          </section>
          <section className="card" aria-label="Highlights">
            <div className="segmented" role="group" aria-label="List">
              {LISTS.map((l) => <button key={l.id} className={l.id === list ? "active" : ""} aria-pressed={l.id === list} onClick={() => setList(l.id)}>{l.label}</button>)}
            </div>
            <Movers rows={r[list]} market={market} />
            <p className="muted small">Only widely traded shares, so tiny stocks don't crowd the list. A big move is not a reason to buy or sell.</p>
          </section>
          <AllCompanies key={market} market={market} />
        </>
      )}
      <p className="muted small">Source: {market === "india" ? "National Stock Exchange of India, for information only" : "Massive (end of day), for your personal use"}.</p>
    </main>
  );
}
