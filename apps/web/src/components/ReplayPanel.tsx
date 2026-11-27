import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import type { Replay } from "../api/types";
import { formatSession } from "../format";
import { ReplayChart } from "./ReplayChart";
import { ErrorState, Loading } from "./States";

const MODEL_LABEL: Record<string, string> = { random_walk: "Random walk (drift + recent vol)", chronos2: "Chronos-2 (zero-shot)" };
const pct = (v: number, d = 1) => `${v >= 0 ? "+" : ""}${(v * 100).toFixed(d)}%`;

function verdict(p: number): string {
  if (p <= 0.1 || p >= 0.9) return "outside the 80% range: a surprise for this model";
  if (p <= 0.25 || p >= 0.75) return "inside the range, in the outer part";
  return "close to the middle of the forecast";
}

export function ReplayPanel({ symbol, lastSession }: { symbol: string; lastSession: string | null }) {
  const defaultMonth = "2024-03";
  const maxMonth = lastSession ? lastSession.slice(0, 7) : undefined;
  const [month, setMonth] = useState(defaultMonth);
  const [cutoff, setCutoff] = useState("");
  const [replay, setReplay] = useState<Replay | null>(null);
  const [model, setModel] = useState("chronos2");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError | null>(null);

  useEffect(() => {  // show the latest saved replay for this symbol, if any
    const ctrl = new AbortController();
    setReplay(null);
    api.replay(symbol, undefined, ctrl.signal).then((r) => { if (r) { setReplay(r); setMonth(r.month); } }, () => {});
    return () => ctrl.abort();
  }, [symbol]);

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      setReplay(await api.runReplay(symbol, month, cutoff || undefined));
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card replay" aria-labelledby="rp-title">
      <div className="card-head">
        <h2 id="rp-title">Forecast replay <span className="tag">what would we have predicted?</span></h2>
      </div>
      <p className="muted small meta-line">
        Pick a month. The models get only the data up to the cutoff (default: the last session before the month),
        forecast every trading day of the month, and the actual path is overlaid.
      </p>
      <form className="replay-form" onSubmit={(e) => { e.preventDefault(); void run(); }}>
        <label>Month <input type="month" value={month} min="2006-01" max={maxMonth} required
          onChange={(e) => setMonth(e.target.value)} /></label>
        <label>Cutoff (optional) <input type="date" value={cutoff} onChange={(e) => setCutoff(e.target.value)} /></label>
        <button className="btn btn-small" type="submit" disabled={busy}>{busy ? "Forecasting…" : "Run replay"}</button>
        {busy && <span className="muted small">First Chronos-2 use loads the model (~10 s).</span>}
      </form>
      {error && <ErrorState error={error} title="Replay failed" />}
      {busy && !replay && <Loading label="Forecasting…" />}
      {replay && (
        <>
          {replay.touches_test_period && (
            <p className="small warn-note" role="note">
              This month is in the sealed test period (from {formatSession(replay.test_period_start)}). The replay is
              logged as having viewed test-period data. Don't tune models based on it.
            </p>
          )}
          <div className="table-wrap">
            <table className="metrics">
              <caption className="sr-only">Replay results by model</caption>
              <thead>
                <tr>
                  <th scope="col">Model</th>
                  <th scope="col" title="Forecast median return from the cutoff to the month's last session">Forecast (median)</th>
                  <th scope="col">80% range</th>
                  <th scope="col">Actual</th>
                  <th scope="col" title="Where the actual month-end fell in the forecast distribution (0.5 = median)">Percentile</th>
                  <th scope="col" title="Share of the month's sessions where the actual price was inside the 80% range">Days in range</th>
                  <th scope="col">Direction</th>
                </tr>
              </thead>
              <tbody>
                {replay.runs.map((r) => {
                  const s = r.scores;
                  return (
                    <tr key={r.id} className={model === r.model ? "selected" : ""} onClick={() => setModel(r.model)}>
                      <th scope="row"><button className="link" onClick={() => setModel(r.model)} aria-pressed={model === r.model}>
                        {MODEL_LABEL[r.model] ?? r.model}</button></th>
                      {s ? (
                        <>
                          <td>{pct(s.median_forecast_return)}</td>
                          <td>{pct(s.range_80[0])} to {pct(s.range_80[1])}</td>
                          <td className={s.actual_return >= 0 ? "up" : "down"}>{pct(s.actual_return)}</td>
                          <td title={verdict(s.month_end_percentile)}>{s.month_end_percentile.toFixed(2)} {s.month_end_in_80 ? "" : "⚠"}</td>
                          <td>{(s.path_coverage_80 * 100).toFixed(0)}%</td>
                          <td>{s.direction_correct == null ? "n/a" : s.direction_correct ? "right" : "wrong"}</td>
                        </>
                      ) : <td colSpan={6} className="muted">No actual prices yet</td>}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="muted small legend">
            {replay.symbol} {replay.month}, cutoff {formatSession(replay.cutoff)} (adj. close {replay.cutoff_price.toFixed(2)}):
            <span className="key key-actual">history</span><span className="key key-point">forecast median</span>
            <span className="key key-band">10–90% range</span><span className="key key-up">actual</span>
          </p>
          <ReplayChart replay={replay} model={model} />
          <p className="muted small">{replay.label} Run <code>finsight-replay --year 2024</code> for every month of a year.</p>
        </>
      )}
    </section>
  );
}
