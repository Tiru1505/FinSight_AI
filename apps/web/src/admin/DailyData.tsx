import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { MarketStatus } from "../api/types";
import { useApi } from "../api/useApi";
import { ErrorState, Loading } from "../components/States";
import { formatDateTimeUtc, formatSession } from "../format";

const RUN = {
  queued: "Waiting for the worker", running: "Running", succeeded: "Done", no_new_data: "Nothing new", failed: "Failed",
} as const;

function MarketCard({ m, onChange }: { m: MarketStatus; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const active = m.runs.some((r) => r.status === "queued" || r.status === "running");
  const current = !!m.latest_session && m.latest_session >= m.expected_session;
  const fetchNow = async () => {
    setBusy(true);
    setError(null);
    try { await api.fetchMarket(m.market); onChange(); } catch (e) { setError((e as ApiError).message); } finally { setBusy(false); }
  };
  return (
    <section className="card">
      <div className="card-head"><h2>{m.market === "india" ? "India (NSE)" : "United States"}</h2>
        <button className="btn btn-small" onClick={() => void fetchNow()} disabled={busy || active || !m.configured}>{active ? "Fetching…" : "Fetch now"}</button></div>
      {!m.configured ? <p className="notice">Not set up. Create a free key at massive.com, add <code>MASSIVE_API_KEY=…</code> to <code>.env</code>, then restart the API and worker.
        US data is for your own use, so only admins see it.</p> : (
        <dl className="facts">
          <div><dt>Newest stored day</dt><dd>{m.latest_session ? formatSession(m.latest_session) : "None yet"} <span className={`pill ${current ? "pill-active" : "pill-waiting"}`}>{current ? "Up to date" : "Waiting for new data"}</span></dd></div>
          <div><dt>Companies and funds</dt><dd>{m.companies.toLocaleString()}</dd></div>
          <div><dt>With full names</dt><dd>{m.named.toLocaleString()}</dd></div>
        </dl>)}
      {error && <p className="bad-text" role="alert">{error}</p>}
      {m.runs.length > 0 && <div className="table-wrap"><table className="metrics plain people">
        <thead><tr><th scope="col">Started</th><th scope="col">Result</th><th scope="col">Day</th><th scope="col">Prices</th><th scope="col">Details</th></tr></thead>
        <tbody>{m.runs.map((r) => <tr key={r.id}><td>{formatDateTimeUtc(r.created_at)}</td>
          <td><span className={`pill ${r.status === "succeeded" ? "pill-active" : r.status === "failed" ? "pill-bad" : "pill-disabled"}`}>{RUN[r.status]}</span></td>
          <td>{r.session_date ? formatSession(r.session_date) : ""}</td><td>{r.received?.toLocaleString() ?? ""}</td><td className="wrap">{r.message}</td></tr>)}</tbody>
      </table></div>}
    </section>
  );
}

export function DailyData() {
  const [tick, setTick] = useState(0);
  const [data, setData] = useState<MarketStatus[] | null>(null);
  const [state, reload] = useApi((s) => api.marketStatus(s), [tick]);
  const [next, setNext] = useState<string | null>(null);
  useEffect(() => { if (state.status === "success") { setData(state.data.markets); setNext(state.data.next_run); } }, [state]);
  const active = data?.some((m) => m.runs.some((r) => r.status === "queued" || r.status === "running"));
  useEffect(() => {
    if (!active) return;
    const t = window.setTimeout(() => setTick((n) => n + 1), 5000);
    return () => window.clearTimeout(t);
  }, [active, tick, data]);
  if (state.status === "error" && !data) return <ErrorState error={state.error} onRetry={reload} />;
  if (!data) return <Loading label="Loading daily data…" />;
  return <>
    <p className="muted">The worker fetches and checks the data when the <strong>US market opens</strong> (9:30 am New York) and again when the <strong>India market opens</strong> (9:15 am India),
      Monday to Friday. It tries again every hour if something goes wrong, and catches up if this computer was off. Markets have only opening trades at that moment, so each run stores the latest finished day.
      {next && <> Next run: <strong>{new Date(next).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" })}</strong> your time.</>}</p>
    {data.map((m) => <MarketCard key={m.market} m={m} onChange={() => setTick((n) => n + 1)} />)}
  </>;
}
