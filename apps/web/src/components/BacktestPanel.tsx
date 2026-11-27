import { useState } from "react";
import { ApiError, api } from "../api/client";
import type { BacktestSummary } from "../api/types";
import { useApi } from "../api/useApi";
import { useAuth } from "../auth";
import { formatSession } from "../format";
import { EquityChart } from "./EquityChart";
import { EmptyState, ErrorState, Loading } from "./States";

const LABEL: Record<string, string> = {
  cash: "Cash",
  buy_and_hold: "Buy & hold",
  sma_trend: "200-day trend rule",
  vol_target_realized: "Vol target (trailing vol)",
  vol_target_model: "Vol target (model ranges)",
  model_direction: "Model direction",
  ppo: "PPO agent (RL)",
};
const ORDER = ["buy_and_hold", "vol_target_realized", "vol_target_model", "ppo", "sma_trend", "model_direction", "cash"];

const pct = (v: number | null | undefined, d = 1) => (v == null ? "n/a" : `${(v * 100).toFixed(d)}%`);

function Table({ runs, selected, onSelect }:
  { runs: BacktestSummary[]; selected: string | null; onSelect: (id: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="metrics">
        <caption className="sr-only">Backtest results by strategy</caption>
        <thead>
          <tr>
            <th scope="col">Strategy</th>
            <th scope="col">CAGR</th>
            <th scope="col">Volatility</th>
            <th scope="col" title="Annualised, 0% risk-free rate; ± is the standard error (Lo 2002)">Sharpe ± SE</th>
            <th scope="col">Max drawdown</th>
            <th scope="col" title="Average fraction of equity invested">Exposure</th>
            <th scope="col">Trades</th>
            <th scope="col" title="Fees and slippage paid, as % of starting capital">Costs</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const m = r.metrics;
            return (
              <tr key={r.id} className={selected === r.id ? "selected" : ""} onClick={() => onSelect(r.id)}>
                <th scope="row">
                  <button className="link" onClick={() => onSelect(r.id)} aria-pressed={selected === r.id}>
                    {LABEL[r.strategy] ?? r.strategy}
                  </button>
                </th>
                <td>{pct(m.cagr)}</td>
                <td>{pct(m.annual_volatility)}</td>
                <td>{m.sharpe == null ? "n/a" : `${m.sharpe.toFixed(2)} ± ${(m.sharpe_se ?? 0).toFixed(2)}`}</td>
                <td className="down">{pct(m.max_drawdown)}</td>
                <td>{m.avg_exposure.toFixed(2)}</td>
                <td>{m.trades}</td>
                <td>{pct(m.costs_pct_of_capital, 2)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function BacktestPanel({ symbol }: { symbol: string }) {
  const { isAdmin } = useAuth();
  const [state, reload] = useApi((s) => api.backtests(symbol, s), [symbol]);
  const [selectedStrategy, setSelectedStrategy] = useState("vol_target_realized");
  const [running, setRunning] = useState(false);
  const [runError, setRunError] = useState<ApiError | null>(null);

  const runs = (state.status === "success" ? state.data.items : [])
    .slice().sort((a, b) => ORDER.indexOf(a.strategy) - ORDER.indexOf(b.strategy));
  const selected = (runs.find((r) => r.strategy === selectedStrategy) ?? runs[0]) ?? null;
  const bh = runs.find((r) => r.strategy === "buy_and_hold") ?? null;
  const [detail] = useApi((s) => (selected ? api.backtest(selected.id, s) : Promise.resolve(null)), [selected?.id]);
  const [bench] = useApi((s) => (bh && bh.id !== selected?.id ? api.backtest(bh.id, s) : Promise.resolve(null)),
    [bh?.id, selected?.id]);

  const rerun = async () => {
    setRunning(true);
    setRunError(null);
    try {
      await api.runBacktest(symbol, "chronos2", 0.15);
      reload();
    } catch (e) {
      setRunError(e as ApiError);
    } finally {
      setRunning(false);
    }
  };

  const first = runs[0];
  return (
    <section className="card backtest" aria-labelledby="bt-title">
      <div className="card-head">
        <h2 id="bt-title">Backtest <span className="tag">paper trading</span></h2>
        <div className="job">
          {isAdmin && <button className="btn btn-small" onClick={rerun} disabled={running}>{running ? "Running…" : "Re-run backtest"}</button>}
          {runError && <span className="small bad-text" role="alert">{runError.message}</span>}
        </div>
      </div>
      {first && (
        <p className="muted small meta-line">
          {first.period_label} period {formatSession(first.period_start)} – {formatSession(first.period_end)} ·
          next-open fills · fees {first.costs.buy_fee_bps}/{first.costs.sell_fee_bps} bp + {first.costs.slippage_bps} bp
          slippage (illustrative) · target vol {pct(first.params.target_vol ?? 0.15, 0)} · rebalance band{" "}
          {pct(first.config.rebalance_band, 0)} · model ranges from {runs.find((r) => r.params.forecast_model)?.params.forecast_model ?? "n/a"}
        </p>
      )}

      {state.status === "loading" && <Loading label="Loading backtests…" />}
      {state.status === "error" && <ErrorState error={state.error} onRetry={reload} />}
      {state.status === "success" && runs.length === 0 && (
        <EmptyState title="No backtests yet">
          Run one with the button above, or from a terminal:
          <pre>{`finsight-backtest --symbols ${symbol}`}</pre>
        </EmptyState>
      )}
      {runs.length > 0 && (
        <>
          <Table runs={runs} selected={selected?.id ?? null}
            onSelect={(id) => setSelectedStrategy(runs.find((r) => r.id === id)!.strategy)} />
          {detail.status === "loading" && <Loading label="Loading equity curve…" />}
          {detail.status === "error" && <ErrorState error={detail.error} />}
          {detail.status === "success" && detail.data && (
            <>
              <p className="muted small legend">
                {LABEL[detail.data.strategy]} vs buy & hold, rebased to 100; lower pane: drawdown.
                <a className="link-inline" href={api.backtestCsvUrl(detail.data.id)} download>Download CSV</a>
              </p>
              <EquityChart strategy={detail.data.points}
                benchmark={detail.data.strategy === "buy_and_hold" ? null
                  : bench.status === "success" && bench.data ? bench.data.points : null}
                label={`${symbol} ${detail.data.strategy} equity curve versus buy and hold`} />
            </>
          )}
          <p className="muted small">
            {state.status === "success" ? state.data.label : ""} Sharpe differences smaller than about two standard
            errors are not evidence of a real edge. Indices are traded as price-return proxies (no dividends).
          </p>
        </>
      )}
    </section>
  );
}
