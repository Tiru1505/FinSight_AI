import { useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type { ForecastJob, ForecastRunSummary, SegmentMetrics } from "../api/types";
import { useApi } from "../api/useApi";
import { useAuth } from "../auth";
import { formatDateTimeUtc, formatSession } from "../format";
import { ForecastChart } from "./ForecastChart";
import { EmptyState, ErrorState, Loading } from "./States";

const MODEL_LABEL: Record<string, string> = {
  persistence: "Persistence (no change)",
  historical_mean: "Historical mean (drift)",
  xgboost: "XGBoost",
  lstm: "LSTM",
  chronos2: "Chronos-2 (zero-shot)",
  xgboost_pooled: "XGBoost pooled",
  qwen3_pooled: "Qwen3 0.6B reader + trained head",
};
const MODEL_ORDER = ["persistence", "historical_mean", "xgboost", "xgboost_pooled", "lstm", "chronos2", "qwen3_pooled"];

function VsMean({ m, model }: { m: SegmentMetrics; model: string }) {
  const r = m.vs_reference;
  if (model === "historical_mean") return <span className="muted" title="This is the reference model">ref</span>;
  if (!r) return <span className="muted" title="Run predates significance testing; re-run this model">n/a</span>;
  const rel = r.bootstrap.rel_mae_change * 100;
  const ci = `${(r.bootstrap.ci_low * 100).toFixed(1)}% to ${(r.bootstrap.ci_high * 100).toFixed(1)}%`;
  const p = r.p_value == null ? "n/a" : r.p_value < 0.001 ? "<0.001" : r.p_value.toFixed(3);
  const cls = r.verdict === "better" ? "up" : r.verdict === "worse" ? "down" : "muted";
  return (
    <span className={cls} title={`MAE change vs historical mean ${rel.toFixed(1)}% (95% CI ${ci}); Diebold-Mariano p = ${p}. ${r.verdict}.`}>
      {rel >= 0 ? "+" : ""}{rel.toFixed(1)}% <span className="small">p={p}</span>
    </span>
  );
}

/** Queues a job for this symbol and follows it. Training happens in finsight-worker. */
function RunModelsButton({ symbol, onDone }: { symbol: string; onDone: () => void }) {
  const [job, setJob] = useState<ForecastJob | null>(null);
  const [error, setError] = useState<ApiError | null>(null);
  const timer = useRef<number | null>(null);
  const active = job && (job.status === "queued" || job.status === "running");

  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  const poll = (id: string) => {
    timer.current = window.setTimeout(async () => {
      try {
        const next = await api.forecastJob(id);
        setJob(next);
        if (next.status === "queued" || next.status === "running") poll(id);
        else onDone();
      } catch (e) {
        setError(e as ApiError);
      }
    }, 2000);
  };

  const start = async () => {
    setError(null);
    try {
      const created = await api.createForecastJob([symbol]);
      setJob(created);
      poll(created.id);
    } catch (e) {
      setError(e as ApiError);
    }
  };

  const waitingTooLong = job?.status === "queued" && Date.now() - new Date(job.created_at).getTime() > 8000;
  return (
    <div className="job">
      <button className="btn btn-small" onClick={start} disabled={!!active}>
        {active ? "Running…" : "Re-run models"}
      </button>
      {job && (
        <span className={`small ${job.status === "failed" ? "bad-text" : "muted"}`} role="status">
          {job.status === "queued" && (waitingTooLong ? "Queued. Is finsight-worker running?" : "Queued")}
          {job.status === "running" && (job.progress ?? "Running")}
          {job.status === "succeeded" && `Done ${formatDateTimeUtc(job.finished_at)}`}
          {job.status === "failed" && `Failed: ${job.error ?? "unknown error"}`}
        </span>
      )}
      {error && <span className="small bad-text" role="alert">{error.message}</span>}
    </div>
  );
}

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
            <th scope="col" title="Relative MAE vs the historical-mean reference, with Diebold-Mariano p-value. Coloured only if p < 0.05.">vs mean</th>
            <th scope="col" title="Share of actual returns inside the 10–90% band; ~80% is calibrated">80% coverage</th>
            <th scope="col" title="Static conformal calibration fitted on walk-forward rows before the validation period">80% static CQR</th>
            <th scope="col" title="Adaptive conformal inference: the band adjusts day by day using only already-realised outcomes">80% adaptive</th>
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
                <td><VsMean m={v} model={r.model_name} /></td>
                <td>{pct(v.coverage_80)}</td>
                <td title={v.conformal ? `band ${v.conformal.correction_bps >= 0 ? "widened" : "narrowed"} by ${Math.abs(v.conformal.correction_bps).toFixed(1)} bp per side; ${v.conformal.calibration_n} calibration rows` : "not enough calibration rows"}>
                  {v.conformal ? pct(v.conformal.coverage_80) : "n/a"}
                </td>
                <td title={v.conformal_adaptive ? `mean band width ${v.conformal_adaptive.mean_width_bps.toFixed(0)} bp, gamma ${v.conformal_adaptive.gamma}` : ""}>
                  {v.conformal_adaptive ? pct(v.conformal_adaptive.coverage_80) : "n/a"}
                </td>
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
  const { isAdmin } = useAuth();
  const [runsState, reload] = useApi((s) => api.forecasts(symbol, s), [symbol]);
  // Selection is by model name so it survives a new batch of runs.
  const [selectedModel, setSelectedModel] = useState("xgboost");
  const runs = (runsState.status === "success" ? runsState.data.items : [])
    .slice().sort((a, b) => MODEL_ORDER.indexOf(a.model_name) - MODEL_ORDER.indexOf(b.model_name));
  const selected = (runs.find((r) => r.model_name === selectedModel) ?? runs[0])?.id ?? null;
  const onSelect = (id: string) => {
    const run = runs.find((r) => r.id === id);
    if (run) setSelectedModel(run.model_name);
  };
  const [detail] = useApi((s) => (selected ? api.forecastRun(selected, "validation", s) : Promise.resolve(null)),
    [selected]);

  return (
    <section className="card forecast" aria-labelledby="fc-title">
      <div className="card-head">
        <h2 id="fc-title">Forecast evaluation <span className="tag">research estimate</span></h2>
        {isAdmin && <RunModelsButton symbol={symbol} onDone={reload} />}
      </div>
      {runs[0] && (
        <p className="muted small meta-line">
          target {runs[0].target} · validation from {formatSession(runs[0].boundaries.validation_start)} ·
          batch {formatDateTimeUtc(runs[0].created_at)} · code {runs[0].code_version}
        </p>
      )}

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
          {runsState.status === "success" && !runsState.data.comparable && (
            <p className="small bad-text" role="note">
              These runs used different data windows or split dates, so their metrics are not directly comparable.
              Re-run all models together.
            </p>
          )}
          <MetricsTable runs={runs} selected={selected} onSelect={onSelect} />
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
