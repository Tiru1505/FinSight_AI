import { useState } from "react";
import { api } from "../api/client";
import type { StockOverview } from "../api/types";
import { useApi } from "../api/useApi";
import { EquityChart } from "../components/EquityChart";
import { EmptyState, ErrorState, Loading } from "../components/States";
import { formatMoney, formatSession, signedPct } from "../format";

const PLANS: Record<string, { name: string; how: string }> = {
  buy_and_hold: { name: "Buy and keep", how: "Buy once and never sell." },
  vol_target_realized: { name: "Careful", how: "Invest less when the price is swinging a lot." },
  sma_trend: { name: "Follow the trend", how: "Stay in only while the price is above its 200-day average." },
  cash: { name: "Keep cash", how: "Don't invest at all." },
};
const AMOUNTS = [10000, 50000, 100000];

/** Backtest results as "what would my money have become?" with pretend money. */
export function WhatIf({ stock }: { stock: StockOverview }) {
  const [amount, setAmount] = useState(AMOUNTS[0]!);
  const [plan, setPlan] = useState("vol_target_realized");
  const [state, reload] = useApi((s) => api.backtests(stock.symbol, s), [stock.symbol]);
  const items = state.status === "success" ? state.data.items : [];
  const runs = Object.keys(PLANS).flatMap((k) => items.filter((r) => r.strategy === k));
  const hold = runs.find((r) => r.strategy === "buy_and_hold");
  const shown = runs.find((r) => r.strategy === plan) ?? hold ?? runs[0];
  const [detail] = useApi((s) => (shown ? api.backtest(shown.id, s) : Promise.resolve(null)), [shown?.id]);
  const [bench] = useApi((s) => (hold ? api.backtest(hold.id, s) : Promise.resolve(null)), [hold?.id]);

  if (state.status === "loading") return <Loading label="Loading results…" />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  if (!runs.length || !shown) return <EmptyState title="Not tested yet">An admin hasn't run this test for {stock.name}.</EmptyState>;

  const top = Math.max(...runs.map((r) => 1 + r.metrics.total_return));
  return (
    <>
      <section className="card">
        <div className="card-head">
          <h2>If you had invested on {formatSession(shown.period_start)}</h2>
          <div className="segmented" role="group" aria-label="Amount">
            {AMOUNTS.map((a) => <button key={a} className={a === amount ? "active" : ""} aria-pressed={a === amount}
              onClick={() => setAmount(a)}>{formatMoney(a, stock.currency)}</button>)}
          </div>
        </div>
        <p className="muted">What it would have become by {formatSession(shown.period_end)}. Choose a plan to see its path.</p>
        <div className="plans">
          {runs.map((r) => {
            const end = amount * (1 + r.metrics.total_return);
            return (
              <button key={r.id} className={`plan ${r.id === shown.id ? "active" : ""}`} aria-pressed={r.id === shown.id} onClick={() => setPlan(r.strategy)}>
                <span className="plan-top"><strong>{PLANS[r.strategy]!.name}</strong><strong>{formatMoney(end, stock.currency)}</strong></span>
                <span className="meter-track" aria-hidden="true"><span style={{ width: `${((1 + r.metrics.total_return) / top) * 100}%` }} /></span>
                <span className="muted small">{PLANS[r.strategy]!.how}</span>
                <span className="small">Result <strong>{signedPct(r.metrics.total_return * 100)}</strong></span>
                <span className="small">Worst drop on the way <strong>{signedPct(r.metrics.max_drawdown * 100)}</strong></span>
              </button>
            );
          })}
        </div>
      </section>
      <section className="card" aria-labelledby="path-title">
        <h3 id="path-title">How “{PLANS[shown.strategy]!.name}” moved over time</h3>
        {detail.status === "loading" && <Loading label="Loading chart…" />}
        {detail.status === "error" && <ErrorState error={detail.error} />}
        {detail.status === "success" && detail.data && <EquityChart strategy={detail.data.points}
          benchmark={shown.strategy !== "buy_and_hold" && bench.status === "success" && bench.data ? bench.data.points : null}
          names={[PLANS[shown.strategy]!.name, "Buy and keep"]}
          label={`${stock.name}: ${PLANS[shown.strategy]!.name} over time`} />}
        <p className="muted small">Top: your money, starting at 100{shown.strategy === "buy_and_hold" ? "" : ", with “buy and keep” dashed"}. Bottom: how far below its best value it was.</p>
      </section>
      <p className="muted small">Pretend money, with estimated fees included and amounts scaled from one test. This is a single past period; a different period could give a different winner.</p>
    </>
  );
}
