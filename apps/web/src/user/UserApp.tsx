import { useState } from "react";
import { api } from "../api/client";
import type { StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { TopBar } from "../auth";
import { ErrorState, Loading } from "../components/States";
import { formatPrice, signedPct } from "../format";
import { Link, navigate, usePath } from "../router";
import { StockPage } from "./StockPage";
import { StockPicker } from "./StockPicker";
import { useWatchlist } from "./useWatchlist";

const BAR_KEY = "finsight-bar";
const isPhone = () => window.matchMedia("(max-width: 820px)").matches;

function Spark({ values, up }: { values: number[]; up: boolean }) {
  if (values.length < 2) return null;
  const lo = Math.min(...values), span = Math.max(...values) - lo || 1;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * 64).toFixed(1)},${(22 - ((v - lo) / span) * 20).toFixed(1)}`);
  return <svg className={`spark ${up ? "up" : "down"}`} viewBox="0 0 64 24" aria-hidden="true">
    <polyline points={pts.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>;
}

export const stockPath = (symbol: string) => `/stock/${encodeURIComponent(symbol)}`;

function StockRow({ s, active, onPick }: { s: StockOverview; active: boolean; onPick: () => void }) {
  const up = (s.change_pct ?? 0) >= 0;
  return (
    <Link to={stockPath(s.symbol)} onClick={onPick} className={`stock-row ${active ? "active" : ""}`} aria-current={active ? "page" : undefined}>
      <span className="stock-name"><strong>{s.name}</strong>
        <span className="muted small">{s.price == null ? "No prices yet" : formatPrice(s.price, s.currency)}</span></span>
      <Spark values={s.spark} up={(s.spark.at(-1) ?? 0) >= (s.spark[0] ?? 0)} />
      {s.change_pct != null && <span className={`change ${up ? "up" : "down"}`}>{signedPct(s.change_pct)}</span>}
    </Link>
  );
}

export function UserApp() {
  const path = usePath();
  const [state, reload] = useApi((s) => api.overview(s), []);
  const list = useWatchlist();
  const [picking, setPicking] = useState(false);
  const [open, setOpen] = useState(() => {
    if (isPhone()) return false; // on a phone the open list would push the stock off the screen
    try { return localStorage.getItem(BAR_KEY) !== "closed"; } catch { return true; }
  });
  const toggleBar = () => {
    setOpen(!open);
    if (!isPhone()) try { localStorage.setItem(BAR_KEY, open ? "closed" : "open"); } catch { /* not remembered */ }
  };

  const stocks = state.status === "success" ? state.data.items : [];
  const mine = (list.symbols ?? []).map((x) => stocks.find((s) => s.symbol === x)).filter((s): s is StockOverview => !!s);
  let wanted: string | null = null;
  if (path.startsWith("/stock/")) {
    try { wanted = decodeURIComponent(path.slice(7)); } catch { /* malformed link: fall back to the first stock */ }
  }
  const current = mine.find((s) => s.symbol === wanted) ?? mine[0] ?? null;
  const loading = state.status === "loading" || (!list.symbols && !list.error);

  return (
    <div className="app">
      <TopBar area="user" />
      {loading && <Loading label="Loading your stocks…" />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} title="Couldn't load stocks" />}
      {list.error && <ErrorState error={list.error} onRetry={list.load} title="Couldn't load your list" />}

      {!loading && state.status === "success" && list.symbols && (mine.length === 0 ? (
        <main className="welcome card">
          <h1>Welcome to FinSight</h1>
          <p className="muted">Pick the stocks you care about. You'll see only those here, and you can change them any time.</p>
          <button className="btn" onClick={() => setPicking(true)}>Choose my stocks</button>
        </main>
      ) : (
        <div className={`layout ${open ? "" : "bar-closed"}`}>
          <aside className="stock-bar" aria-label="My stocks">
            <div className="stock-bar-head">
              {/* The label stays visible when the bar is closed, so it's clear what opens. */}
              <button className="btn-quiet" onClick={toggleBar} aria-expanded={open} aria-controls="my-stocks">
                <span aria-hidden="true">{open ? "‹" : "›"}</span> {open ? "Hide list" : "My stocks"}</button>
              {open && <button className="btn-quiet" onClick={() => setPicking(true)}>Edit list</button>}
            </div>
            <nav id="my-stocks" hidden={!open}>
              {mine.map((s) => <StockRow key={s.symbol} s={s} active={s.symbol === current?.symbol}
                onPick={() => { if (isPhone()) setOpen(false); }} />)}
            </nav>
          </aside>
          <main>{current && <StockPage key={current.symbol} stock={current} />}</main>
        </div>
      ))}
      {picking && <StockPicker stocks={stocks} chosen={list.symbols ?? []} onClose={() => setPicking(false)}
        onSave={async (next) => {
          await list.save(next);
          if (next.length && (!current || !next.includes(current.symbol))) navigate(stockPath(next[0]!), true);
        }} />}
      <footer className="foot">For learning only. Not financial advice, and no real money is traded. Prices may be delayed or revised.</footer>
    </div>
  );
}
