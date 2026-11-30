import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { Bar } from "../api/types";
import { useApi } from "../api/useApi";
import { ErrorState, Loading } from "../components/States";
import { formatSession } from "../format";
import { PriceCard, StockHead, YearFacts } from "./StockPage";

/** A whole-market company: prices and plain facts. The models cover only a few stocks, so no prediction tabs here. */
export function CompanyPage({ symbol, inList, onAdd }: { symbol: string; inList: boolean; onAdd: (symbol: string) => Promise<void> }) {
  const [state, reload] = useApi((s) => api.company(symbol, s), [symbol]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (state.status === "loading") return <Loading label="Loading prices… the first time takes a few seconds." />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} title="Couldn't load this company" />;
  const { company, bars, note, actions, source, active } = state.data;
  const add = async () => {
    setBusy(true);
    setError(null);
    try { await onAdd(symbol); } catch (e) { setError((e as ApiError).message); } finally { setBusy(false); }
  };
  return (
    <>
      <StockHead stock={company} />
      {!inList && <div><button className="btn" onClick={() => void add()} disabled={busy}>{busy ? "Adding…" : "Add to my stocks"}</button>
        {error && <p className="bad-text" role="alert">{error}</p>}</div>}
      {!active && <p className="notice notice-warn">This stock is no longer on the exchange's list, so it isn't updated any more.</p>}
      {note && <p className="notice notice-warn">{note} <button className="btn-quiet" onClick={reload}>Try again</button></p>}
      <PriceCard stock={company} bars={bars as unknown as Bar[]} />
      <YearFacts stock={company} />
      {actions.length > 0 && <section className="card"><h3>Dividends, splits and bonuses in the last year</h3>
        <ul className="plain-list">{[...actions].reverse().map((a) => <li key={a.date + a.text}>{formatSession(a.date)}: {a.text}</li>)}</ul></section>}
      <p className="muted small">Prices from {source}{source === "NSE" ? ", adjusted for splits and bonuses but not dividends" : ""}. Prediction tests cover only the stocks the models follow.</p>
    </>
  );
}
