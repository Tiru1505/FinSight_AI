import { useState, type ReactNode } from "react";
import { api, ApiError } from "../api/client";
import type { AdminUser, StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { TopBar, useAuth } from "../auth";
import { AssistantPanel } from "../components/AssistantPanel";
import { BacktestPanel } from "../components/BacktestPanel";
import { ForecastPanel } from "../components/ForecastPanel";
import { PriceChart } from "../components/PriceChart";
import { ProvenancePanel } from "../components/ProvenancePanel";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { formatDateTimeUtc, formatSession, monthsBefore } from "../format";
import { Link } from "../router";
import { DailyData } from "./DailyData";

const SECTIONS = [
  { id: "", label: "Overview", help: "Is everything healthy?" },
  { id: "people", label: "People", help: "Approve accounts and set who is an admin." },
  { id: "daily", label: "Daily data", help: "Every listed company, fetched and checked automatically each day." },
  { id: "models", label: "Models", help: "Run and compare the prediction models." },
  { id: "backtests", label: "Backtests", help: "Test trading rules on past data." },
  { id: "documents", label: "Documents", help: "Add reports the assistant can read." },
  { id: "data", label: "Model data", help: "Where the prices behind the models come from and how fresh they are." },
] as const;

function Stat({ label, value, to, alert }: { label: string; value: ReactNode; to?: string; alert?: boolean }) {
  const body = <><span className="muted small">{label}</span><strong className="big">{value}</strong></>;
  return to ? <Link to={to} className={`card stat ${alert ? "stat-alert" : ""}`}>{body}</Link> : <div className="card stat">{body}</div>;
}

function Overview() {
  const [ready] = useApi((s) => api.ready(s), []);
  const [state, reload] = useApi((s) => api.adminOverview(s), []);
  if (state.status === "loading") return <Loading label="Loading system status…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  const o = state.data;
  const healthy = ready.status === "success" && ready.data.status === "ready";
  const routes = Object.entries(o.routes).sort((a, b) => b[1].requests - a[1].requests).slice(0, 12);
  return (
    <>
      <div className="stat-grid">
        <Stat label="System" value={ready.status === "loading" ? "Checking…" : healthy ? "Healthy" : "Needs attention"} />
        <Stat label="Waiting for approval" value={o.users_waiting} to="/admin/people" alert={o.users_waiting > 0} />
        <Stat label="Accounts" value={o.users} to="/admin/people" />
        <Stat label="Signed-in sessions" value={o.active_sessions} />
        <Stat label="Documents" value={o.documents} to="/admin/documents" />
        <Stat label="Questions, last 24 h" value={o.assistant_queries_24h} />
        <Stat label="Model jobs running or queued" value={(o.forecast_jobs.running ?? 0) + (o.forecast_jobs.queued ?? 0)} />
        <Stat label="Server errors since start" value={o.server_errors} />
      </div>
      <section className="card">
        <div className="card-head"><h2>Busiest requests since the server started</h2><button className="btn-quiet" onClick={reload}>Refresh</button></div>
        <div className="table-wrap"><table className="metrics plain">
          <thead><tr><th scope="col">Request</th><th scope="col">Count</th><th scope="col">Typical time</th><th scope="col">Slow (95%)</th><th scope="col">Errors</th></tr></thead>
          <tbody>{routes.map(([k, r]) => <tr key={k}><th scope="row"><code>{k}</code></th><td>{r.requests}</td>
            <td>{r.latency_ms ? `${r.latency_ms.p50} ms` : "n/a"}</td><td>{r.latency_ms ? `${r.latency_ms.p95} ms` : "n/a"}</td>
            <td>{r.by_status["5xx"] ?? 0}</td></tr>)}</tbody>
        </table></div>
      </section>
    </>
  );
}

const STATUS = { waiting: "Waiting", active: "Active", disabled: "Off" } as const;

function People() {
  const { me } = useAuth();
  const [state, reload] = useApi((s) => api.adminUsers(s), []);
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const change = async (u: AdminUser, patch: { status?: "active" | "disabled"; role?: "admin" | "viewer" }, ask?: string) => {
    if (ask && !window.confirm(ask)) return;
    setBusy(u.id);
    setError(null);
    try { await api.updateUser(u.id, patch); reload(); } catch (e) { setError((e as ApiError).message); } finally { setBusy(null); }
  };

  if (state.status === "loading") return <Loading label="Loading people…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  const { items, signup, google_enabled } = state.data;
  return (
    <>
      <p className="notice">{!google_enabled ? "Google sign-in is not set up. See docs/google-sign-in.md."
        : signup === "approval" ? "Anyone can ask to join with Google. They get in only after you approve them."
          : signup === "open" ? "Anyone with a Google account can join straight away." : "New Google accounts are closed. Only existing people can sign in."}</p>
      {error && <p className="notice notice-warn" role="alert">{error}</p>}
      {items.length === 0 ? <EmptyState title="No accounts yet">Accounts appear here after people sign in.</EmptyState> : (
        <section className="card"><div className="table-wrap"><table className="metrics plain people">
          <thead><tr><th scope="col">Person</th><th scope="col">Status</th><th scope="col">Role</th><th scope="col">Signs in with</th><th scope="col">Last sign-in</th><th scope="col">Actions</th></tr></thead>
          <tbody>{items.map((u) => {
            const self = u.email === me?.user?.email;
            return (
              <tr key={u.id}>
                <th scope="row">{u.name ?? u.email}{self && <span className="muted"> (you)</span>}{u.name && <span className="muted small block">{u.email}</span>}</th>
                <td><span className={`pill pill-${u.status}`}>{STATUS[u.status]}</span></td>
                <td>{u.role === "admin" ? "Admin" : "User"}</td>
                <td>{u.sign_in.map((x) => (x === "google" ? "Google" : "Password")).join(", ") || "n/a"}</td>
                <td>{u.last_login_at ? formatDateTimeUtc(u.last_login_at) : "Never"}</td>
                <td className="row-actions">
                  {u.status === "waiting" && <><button className="btn btn-small" disabled={busy === u.id} onClick={() => void change(u, { status: "active" })}>Approve</button>
                    <button className="btn-quiet" disabled={busy === u.id} onClick={() => void change(u, { status: "disabled" })}>Refuse</button></>}
                  {u.status === "disabled" && <button className="btn-quiet" disabled={busy === u.id} onClick={() => void change(u, { status: "active" })}>Turn on</button>}
                  {u.status === "active" && !self && <>
                    {u.fixed_admin ? <span className="muted small">Admin by settings</span> : u.role === "viewer"
                      ? <button className="btn-quiet" disabled={busy === u.id} onClick={() => void change(u, { role: "admin" }, `Make ${u.email} an admin? They will be able to manage people and documents.`)}>Make admin</button>
                      : <button className="btn-quiet" disabled={busy === u.id} onClick={() => void change(u, { role: "viewer" })}>Make user</button>}
                    <button className="btn-quiet" disabled={busy === u.id} onClick={() => void change(u, { status: "disabled" }, `Turn off ${u.email}? They will be signed out.`)}>Turn off</button></>}
                </td>
              </tr>
            );
          })}</tbody>
        </table></div></section>
      )}
    </>
  );
}

function DataSection({ stock }: { stock: StockOverview }) {
  const start = stock.as_of ? monthsBefore(stock.as_of, 12) : undefined;
  const [state, reload] = useApi((s) => api.marketData(stock.symbol, { start, limit: 5000 }, s), [stock.symbol, start]);
  if (state.status === "loading") return <Loading label="Loading data…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  if (!state.data.bars.length) {
    return <EmptyState title="No prices stored">Load them on the server:
      <pre>{`finsight-download --symbols ${stock.symbol}\nfinsight-import --symbols ${stock.symbol}`}</pre></EmptyState>;
  }
  return <>
    <section className="card"><div className="card-head"><h2>Daily prices, last 12 months to {formatSession(stock.as_of)}</h2></div>
      <PriceChart bars={state.data.bars} view="raw" showVolume={stock.kind === "equity"} label={`${stock.name} daily prices`} /></section>
    <ProvenancePanel data={state.data} />
  </>;
}

function ForStock({ render }: { render: (s: StockOverview) => ReactNode }) {
  const [state, reload] = useApi((s) => api.overview([], s), []);
  const [symbol, setSymbol] = useState<string | null>(null);
  if (state.status === "loading") return <Loading label="Loading stocks…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  const items = state.data.items.filter((s) => s.source === "models");
  const stock = items.find((s) => s.symbol === symbol) ?? items[0];
  if (!stock) return <EmptyState title="No stocks configured">Import market data first.</EmptyState>;
  return <>
    <label className="stock-select">Stock
      <select className="field" value={stock.symbol} onChange={(e) => setSymbol(e.target.value)}>
        {items.map((s) => <option key={s.symbol} value={s.symbol}>{s.name} ({s.symbol})</option>)}
      </select></label>
    <div key={stock.symbol} className="tab-panel">{render(stock)}</div>
  </>;
}

export function AdminApp({ section }: { section: string }) {
  const current = SECTIONS.find((s) => s.id === section) ?? SECTIONS[0];
  return (
    <div className="app">
      <TopBar area="admin" />
      <div className="layout">
        <nav className="admin-nav" aria-label="Admin sections">
          {SECTIONS.map((s) => <Link key={s.id} to={s.id ? `/admin/${s.id}` : "/admin"} className={s.id === current.id ? "active" : ""}
            aria-current={s.id === current.id ? "page" : undefined}>{s.label}</Link>)}
        </nav>
        <main>
          <div><h1>{current.label}</h1><p className="muted">{current.help}</p></div>
          {current.id === "" && <Overview />}
          {current.id === "people" && <People />}
          {current.id === "daily" && <DailyData />}
          {current.id === "models" && <ForStock key="m" render={(s) => <ForecastPanel symbol={s.symbol} />} />}
          {current.id === "backtests" && <ForStock key="b" render={(s) => <BacktestPanel symbol={s.symbol} />} />}
          {current.id === "documents" && <ForStock key="d" render={(s) => <AssistantPanel symbol={s.symbol} name={s.name} />} />}
          {current.id === "data" && <ForStock key="x" render={(s) => <DataSection stock={s} />} />}
        </main>
      </div>
    </div>
  );
}
