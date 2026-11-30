import { api } from "../api/client";
import type { ForecastRunSummary, StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { formatSession } from "../format";

const SIMPLE = new Set(["persistence", "historical_mean"]);

function Meter({ label, value, note }: { label: string; value: number; note: string }) {
  return (
    <div className="meter">
      <div className="meter-head"><span>{label}</span><strong>{(value * 100).toFixed(0)}%</strong></div>
      <div className="meter-track" aria-hidden="true"><span style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} /></div>
      <p className="muted small">{note}</p>
    </div>
  );
}

/** Evaluation results for this stock, in plain words. Full tables live in the admin dashboard. */
export function Predictable({ stock }: { stock: StockOverview }) {
  const [state, reload] = useApi((s) => api.forecasts(stock.symbol, s), [stock.symbol]);
  if (state.status === "loading") return <Loading label="Loading test results…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  const runs = state.data.items;
  const smart = runs.filter((r) => !SIMPLE.has(r.model_name));
  const tested = smart.filter((r) => r.validation.vs_reference);
  if (!runs[0] || !tested.length) {
    return <EmptyState title="Not tested yet">An admin hasn't run the prediction tests for {stock.name}.</EmptyState>;
  }

  const better = tested.filter((r) => r.validation.vs_reference!.verdict === "better");
  const gain = better.length ? Math.max(...better.map((r) => -r.validation.vs_reference!.bootstrap.rel_mae_change * 100)) : 0;
  const n = tested[0]!.validation.n;
  // The median model, not the best one: picking the winner afterwards would flatter the result.
  const mid = (xs: number[]) => xs.sort((a, b) => a - b)[Math.floor((xs.length - 1) / 2)];
  const right = mid(smart.map((r) => r.validation.directional_accuracy).filter((v): v is number => v != null));
  const upShare = smart.map((r) => r.validation.actual_up_share).find((v) => v != null);
  const inside = mid(smart.map((r: ForecastRunSummary) => r.validation.conformal_adaptive?.coverage_80).filter((v): v is number => v != null));
  const always = upShare == null ? null : Math.max(upShare, 1 - upShare);

  return (
    <>
      <section className="card answer-card">
        <p className="eyebrow">Short answer</p>
        <h2>{better.length === 0 ? "No. Tomorrow's move can't be predicted reliably."
          : `Barely. ${better.length} of ${tested.length} models did slightly better than a simple average.`}</h2>
        <p>We tested {tested.length} computer models on {n.toLocaleString()} past trading days of {stock.name}, always hiding the future from them.{" "}
          {better.length === 0 ? "None clearly beat simply guessing the usual average move."
            : `The best improvement was ${gain.toFixed(1)}%, which can happen by luck and is too small to act on.`}</p>
      </section>
      <div className="fact-grid two">
        {right != null && <section className="card"><h3>Guessing up or down</h3>
          <Meter label="Typical model was right" value={right} note={always == null ? "50% is a coin flip."
            : `Always guessing “${upShare! >= 0.5 ? "up" : "down"}” would have been right ${(always * 100).toFixed(0)}% of the time.`} /></section>}
        {inside != null && <section className="card"><h3>Giving an honest range</h3>
          <Meter label="Real move landed inside the range" value={inside}
            note="The range is meant to hold 80% of days. Close to 80% means it describes uncertainty well, even though it can't say which way the price will go." /></section>}
      </div>
      <section className="card"><h3>What this means for you</h3>
        <ul className="plain-list">
          <li>Don't trust anyone, or any app, that promises tomorrow's price.</li>
          <li>It is more useful to know how much a stock can swing. See “How bumpy it is” in Overview.</li>
        </ul></section>
      <p className="muted small">Test period: {formatSession(runs[0].boundaries.validation_start)} to {formatSession(runs[0].boundaries.test_start)}. Past results only; these are not live predictions.</p>
    </>
  );
}
