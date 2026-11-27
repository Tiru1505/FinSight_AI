import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { ForecastRunSummary, SegmentMetrics } from "../api/types";
import { useApi } from "../api/useApi";
import { formatDateTimeUtc, formatSession } from "../format";
import { ForecastChart } from "./ForecastChart";
import { EmptyState, ErrorState, Loading } from "./States";

const MODEL_LABEL: Record<string, string> = {
  persistence: "Persistence (no change)",
  historical_mean: "Historical mean (drift)",
};

const num = (v: number | null | undefined, digits = 1) => (v == null ? "n/a" : v.toFixed(digits));
const pct = (v: number | null | undefined) => (v == null ? "n/a" : `${(v * 100).toFixed(1)}%`);

function MetricsTable({ runs, selected, onSelect }:
  { runs: ForecastRunSummary[]; selected: string | null; onSelect: (id: string) => void }) {
  const best = Math.min(...runs.map((r) => r.validation.mae_bps ?? Infinity));
  return (
    <div className="table-wrap">
      <table className="metrics">
        <caption className="sr-only">Validation metrics by model</caption>
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col" title="Mean absolute error of next-session log return, validation segment">MAE (bp)</th>
            <th scope="col">RMSE (bp)</th>
            <th scope="col" title="Share of non-zero forecasts with the right sign">Direction</th>
            <th scope="col" title="Share of actual returns inside the 10–90% band; ~80% is calibrated">80% coverage</th>
            <th scope="col" title="Mean MAE over expanding walk-forward folds (train+validation)">Walk-fwd MAE</th>
            <th scope="col">Test</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const v: SegmentMetrics = r.validation;
            return (
              <tr key={r.id} className={selected === r.id ? "selected" : ""} onClick={() => onSelect(r.id)}>
                <th scope="row">
                  <button className="link" onClick={() => onSelect(r.id)} aria-pressed={selected === r.id}>
                    {MODEL_LABEL[r.model_name] ?? r.model_name}
                  </button>
                </th>
                <td className={v.mae_bps === best ? "best" : ""}>{num(v.mae_bps)}</td>
                <td>{num(v.rmse_bps)}</td>
                <td>{v.directional_accuracy == null ? <span className="muted" title="Predicts zero change; direction undefined">n/a</span> : pct(v.directional_accuracy)}</td>
                <td>{pct(v.coverage_80)}</td>
                <td>{num(r.walk_forward_mean.mae_bps)}</td>
                <td>{r.test ? num(r.test.mae_bps) : <span className="muted" title="Test set is sealed until models are frozen">sealed</span>}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function ForecastPanel({ symbol }: { symbol: string }) {
  const [runsState, reload] = useApi((s) => api.forecasts(symbol, s), [symbol]);
  const [selected, setSelected] = useState<string | null>(null);
  const runs = runsState.status === "success" ? runsState.data.items : [];
  useEffect(() => {
    if (runs.length && !runs.some((r) => r.id === selected)) {
      setSelected((runs.find((r) => r.model_name === "historical_mean") ?? runs[0]!).id);
    }
  }, [runs, selected]);
  const [detail] = useApi((s) => (selected ? api.forecastRun(selected, "validation", s) : Promise.resolve(null)),
    [selected]);

  return (
    <section className="card forecast" aria-labelledby="fc-title">
      <div className="card-head">
        <h2 id="fc-title">Forecast evaluation <span className="tag">research estimate</span></h2>
        {runs[0] && (
          <span className="muted small">
            target {runs[0].target} · validation from {formatSession(runs[0].boundaries.validation_start)} ·
            run {formatDateTimeUtc(runs[0].created_at)} · code {runs[0].code_version}
          </span>
        )}
      </div>

      {runsState.status === "loading" && <Loading label="Loading forecast runs…" />}
      {runsState.status === "error" && <ErrorState error={runsState.error} onRetry={reload} />}
      {runsState.status === "success" && runs.length === 0 && (
        <EmptyState title="No forecast runs yet">
          Run the baselines first:
          <pre>{`finsight-forecast --symbols ${symbol}`}</pre>
        </EmptyState>
      )}
      {runs.length > 0 && (
        <>
          <MetricsTable runs={runs} selected={selected} onSelect={setSelected} />
          {detail.status === "loading" && <Loading label="Loading predictions…" />}
          {detail.status === "error" && <ErrorState error={detail.error} />}
          {detail.status === "success" && detail.data && (
            <>
              <p className="muted small legend">
                Validation segment, {detail.data.predictions.length} sessions:
                <span className="key key-actual">actual next-session return</span>
                <span className="key key-point">forecast</span>
                <span className="key key-band">10–90% interval</span>
              </p>
              <ForecastChart predictions={detail.data.predictions}
                label={`${symbol} ${detail.data.model_name} validation forecasts versus actual returns`} />
            </>
          )}
          <p className="muted small">
            {runsState.status === "success" ? runsState.data.label : ""} Baselines are the bar later models must
            beat on these same rows. Daily returns are noisy and these samples are small, so small differences
            between models may not be meaningful.
          </p>
        </>
      )}
    </section>
  );
}
