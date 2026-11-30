import { useEffect, useRef, useState } from "react";
import { api, type ApiError } from "../api/client";
import type { CompanyRow, StockOverview } from "../api/types";
import { useAuth } from "../auth";

const GROUPS = [{ id: "india", label: "India" }, { id: "usa", label: "United States" }] as const;

/** Dialog for choosing which stocks are in "My stocks". */
export function StockPicker({ stocks, chosen, onSave, onClose }: {
  stocks: StockOverview[]; chosen: string[]; onSave: (symbols: string[]) => Promise<void>; onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const [picked, setPicked] = useState(chosen);
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const { isAdmin } = useAuth();
  const [found, setFound] = useState<CompanyRow[]>([]);
  useEffect(() => {
    const text = query.trim();
    if (text.length < 2) { setFound([]); return; }
    const ctrl = new AbortController();
    const t = window.setTimeout(() => {
      const markets = isAdmin ? (["india", "usa"] as const) : (["india"] as const);
      Promise.all(markets.map((market) => api.companies({ market, q: text, size: 12 }, ctrl.signal).then((r) => r.items)))
        .then((r) => setFound(r.flat()), () => { /* the list below still works */ });
    }, 250);
    return () => { ctrl.abort(); window.clearTimeout(t); };
  }, [query, isAdmin]);

  useEffect(() => { const d = ref.current!; if (!d.open) d.showModal(); }, []);

  const toggle = (s: string) => setPicked((p) => (p.includes(s) ? p.filter((x) => x !== s) : [...p, s]));
  const q = query.trim().toLowerCase();
  const match = (s: StockOverview) => !q || s.name.toLowerCase().includes(q) || s.symbol.toLowerCase().includes(q);

  const more = found.filter((c) => !stocks.some((s) => s.symbol === c.symbol));

  const save = async () => {
    setBusy(true);
    setError(null);
    try { await onSave(picked); onClose(); } catch (e) { setError((e as ApiError).message); setBusy(false); }
  };

  return (
    <dialog ref={ref} className="picker-dialog" aria-labelledby="pick-title" onClose={onClose}>
      <div className="dialog-head">
        <h2 id="pick-title">Choose your stocks</h2>
        <button className="btn-quiet" onClick={onClose}>Cancel</button>
      </div>
      <label className="sr-only" htmlFor="pick-q">Search stocks</label>
      <input id="pick-q" className="field" type="search" placeholder="Search every company, e.g. SBIN" value={query}
        onChange={(e) => setQuery(e.target.value)} />
      <div className="dialog-body">
        {GROUPS.map((g) => {
          const list = stocks.filter((s) => s.market === g.id && s.source === "models" && match(s));
          if (!list.length) return null;
          return (
            <fieldset key={g.id}>
              <legend>{g.label}: stocks with prediction tests</legend>
              {list.map((s) => (
                <label key={s.symbol} className="pick-row">
                  <input type="checkbox" checked={picked.includes(s.symbol)} onChange={() => toggle(s.symbol)} />
                  <span><strong>{s.name}</strong><span className="muted small">{s.symbol}{s.kind === "index" ? " · market index" : ""}</span></span>
                </label>
              ))}
            </fieldset>
          );
        })}
        {stocks.some((s) => s.source === "market" && match(s)) && <fieldset><legend>Other companies in your list</legend>
          {stocks.filter((s) => s.source === "market" && match(s)).map((s) => (
            <label key={s.symbol} className="pick-row">
              <input type="checkbox" checked={picked.includes(s.symbol)} onChange={() => toggle(s.symbol)} />
              <span><strong>{s.name}</strong><span className="muted small">{s.symbol.slice(3)}</span></span>
            </label>))}</fieldset>}
        {more.length > 0 && <fieldset><legend>More companies</legend>
          {more.map((c) => (
            <label key={c.symbol} className="pick-row">
              <input type="checkbox" checked={picked.includes(c.symbol)} onChange={() => toggle(c.symbol)} />
              <span><strong>{c.name}</strong><span className="muted small">{c.ticker} · {c.market === "india" ? "India" : "US"}</span></span>
            </label>))}</fieldset>}
        {!more.length && !stocks.some(match) && <p className="muted">Nothing matches “{query}”.</p>}
      </div>
      {error && <p className="bad-text" role="alert">{error}</p>}
      <button className="btn btn-wide" onClick={() => void save()} disabled={busy}>
        {busy ? "Saving…" : `Save ${picked.length} stock${picked.length === 1 ? "" : "s"}`}</button>
    </dialog>
  );
}
