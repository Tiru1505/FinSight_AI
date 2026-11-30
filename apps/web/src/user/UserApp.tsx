import { useRef, useState } from "react";
import { api } from "../api/client";
import type { StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { TopBar } from "../auth";
import { ErrorState, Loading } from "../components/States";
import { formatPrice, signedPct } from "../format";
import { Link, navigate, usePath } from "../router";
import { CompanyPage } from "./CompanyPage";
import { MarketToday, stockHref } from "./MarketToday";
import { StockPage } from "./StockPage";
import { StockPicker } from "./StockPicker";
import { localCompanies, useWatchlist } from "./useWatchlist";

const BAR_KEY = "finsight-bar";
const isPhone = () => window.matchMedia("(max-width: 820px)").matches;

function Spark({ values, up }: { values: number[]; up: boolean }) {
  if (values.length < 2) return null;
  const lo = Math.min(...values), span = Math.max(...values) - lo || 1;
  const pts = values.map((v, i) => `${((i / (values.length - 1)) * 64).toFixed(1)},${(22 - ((v - lo) / span) * 20).toFixed(1)}`);
  return <svg className={`spark ${up ? "up" : "down"}`} viewBox="0 0 64 24" aria-hidden="true">
    <polyline points={pts.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5" /></svg>;
}

function StockRow({ s, active, onPick }: { s: StockOverview; active: boolean; onPick: () => void }) {
  const up = (s.change_pct ?? 0) >= 0;
  return (
    <Link to={stockHref(s.symbol)} onClick={onPick} className={`stock-row ${active ? "active" : ""}`} aria-current={active ? "page" : undefined}>
      <span className="stock-name"><strong>{s.name}</strong>
        <span className="muted small">{s.price == null ? "No prices yet" : formatPrice(s.price, s.currency)}</span></span>
      <Spark values={s.spark} up={(s.spark.at(-1) ?? 0) >= (s.spark[0] ?? 0)} />
      {s.change_pct != null && <span className={`change ${up ? "up" : "down"}`}>{signedPct(s.change_pct)}</span>}
    </Link>
  );
}

export function UserApp() {
  const path = usePath();
  const [state, reload] = useApi((s) => api.overview(localCompanies(), s), []);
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

  // Keep showing the last list while it refreshes (e.g. after adding a company).
  const last = useRef<StockOverview[] | null>(null);
  if (state.status === "success") last.current = state.data.items;
  const stocks = last.current ?? [];
  const mine = (list.symbols ?? []).map((x) => stocks.find((s) => s.symbol === x)).filter((s): s is StockOverview => !!s);
  let wanted: string | null = null;
  if (path.startsWith("/stock/")) {
    try { wanted = decodeURIComponent(path.slice(7)); } catch { /* malformed link: fall back to the first stock */ }
  }
  // A market link to a stock the models follow opens its fuller page.
  const twin = wanted?.startsWith("IN:") ? `${wanted.slice(3)}.NS` : wanted?.startsWith("US:") ? wanted.slice(3) : null;
  if (twin && stocks.some((s) => s.symbol === twin && s.source === "models")) wanted = twin;
  const isCompany = !!wanted && /^(IN|US):/.test(wanted);
  const viewing = isCompany ? null : stocks.find((s) => s.symbol === wanted && s.source === "models");
  const current = mine.find((s) => s.symbol === wanted) ?? viewing ?? (isCompany ? null : mine[0]) ?? null;
  const shown = current?.symbol ?? (isCompany ? wanted : null);
  const add = async (symbol: string) => { await list.save([...(list.symbols ?? []), symbol]); reload(); };
  const loading = !last.current && state.status === "loading" || (!list.symbols && !list.error);

  return (
    <div className="app">
      <TopBar area="user" />
      <nav className="main-nav" aria-label="Main">
        <Link to="/" className={path === "/market" ? "" : "active"} aria-current={path === "/market" ? undefined : "page"}>My stocks</Link>
        <Link to="/market" className={path === "/market" ? "active" : ""} aria-current={path === "/market" ? "page" : undefined}>Market today</Link>
      </nav>
      {path === "/market" && <MarketToday />}
      {path !== "/market" && <>
      {loading && <Loading label="Loading your stocks…" />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} title="Couldn't load stocks" />}
      {list.error && <ErrorState error={list.error} onRetry={list.load} title="Couldn't load your list" />}

      {!loading && last.current && list.symbols && (mine.length === 0 && !shown ? (
        <main className="welcome card">
          <h1>Welcome to FinSight</h1>
          <p className="muted">Pick the stocks you care about. You'll see only those here, and you can change them any time.</p>
          <button className="btn" onClick={() => setPicking(true)}>Choose my stocks</button>
          <Link to="/market" className="btn-quiet">Or see the whole market first</Link>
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
              {mine.length === 0 && <p className="muted small">Your list is empty.</p>}
              {mine.map((s) => <StockRow key={s.symbol} s={s} active={s.symbol === shown}
                onPick={() => { if (isPhone()) setOpen(false); }} />)}
            </nav>
          </aside>
          <main>
            {shown && /^(IN|US):/.test(shown)
              ? <CompanyPage key={shown} symbol={shown} inList={list.symbols.includes(shown)} onAdd={add} />
              : current && <StockPage key={current.symbol} stock={current} />}
          </main>
        </div>
      ))}
      {picking && <StockPicker stocks={stocks} chosen={list.symbols ?? []} onClose={() => setPicking(false)}
        onSave={async (next) => {
          await list.save(next);
          reload();
          if (next.length && (!shown || !next.includes(shown))) navigate(stockHref(next[0]!), true);
        }} />}
      </>}
      <footer className="foot">For learning only. Not financial advice, and no real money is traded. Prices may be delayed or revised.</footer>
    </div>
  );
}
