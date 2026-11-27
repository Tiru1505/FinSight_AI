"""Train PPO agents and evaluate them on the validation period against non-RL strategies.

    finsight-rl                                   # all symbols, 3 seeds, 100k steps each
    finsight-rl --symbols ^GSPC AAPL --seeds 0 1 2 3 4 --timesteps 200000

Protocol: train on the training period only (random 252-session episodes); evaluate each
seed's deterministic policy once on the validation period through the SAME backtest engine
as every other strategy; the sealed test period is never used. Results are saved as a
backtest batch (all standard strategies + "ppo", the median-Sharpe seed, with every seed's
metrics recorded) so the dashboard shows them side by side. Paper trading only.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
import uuid
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from finsight.backtesting.engine import COSTS, BacktestConfig, run_backtest
from finsight.backtesting.metrics import performance
from finsight.core.config import REPO_ROOT
from finsight.rl.data import SymbolPeriods
from finsight.rl.env import ACTION_TARGET, TradingEnv

log = logging.getLogger("finsight.rl")
RL_ROOT = REPO_ROOT / "models" / "rl"


@dataclass(frozen=True)
class PPOConfig:
    timesteps: int = 100_000
    episode_length: int = 252
    n_steps: int = 2048
    batch_size: int = 256
    n_epochs: int = 10
    learning_rate: float = 3e-4
    gamma: float = 0.99
    ent_coef: float = 0.01
    net_arch: tuple[int, ...] = (64, 64)
    risk_penalty: float = 0.0


def train_seed(p: SymbolPeriods, seed: int, cfg: PPOConfig, bt: BacktestConfig):
    import torch
    from stable_baselines3 import PPO

    torch.manual_seed(seed)
    env = TradingEnv(p.train, COSTS[p.market], bt, episode_length=cfg.episode_length, risk_penalty=cfg.risk_penalty)
    model = PPO("MlpPolicy", env, learning_rate=cfg.learning_rate, n_steps=cfg.n_steps, batch_size=cfg.batch_size,
                n_epochs=cfg.n_epochs, gamma=cfg.gamma, ent_coef=cfg.ent_coef, seed=seed, device="cpu",
                policy_kwargs={"net_arch": list(cfg.net_arch)}, verbose=0)
    t0 = time.perf_counter()
    model.learn(total_timesteps=cfg.timesteps)
    return model, round(time.perf_counter() - t0, 1)


def policy_weights(model, p: SymbolPeriods, bt: BacktestConfig) -> tuple[pd.Series, dict]:
    """Run the deterministic policy through the validation period. The target decided at close t
    becomes the backtester's weight for t (BUY 1, SELL 0, HOLD = no new signal)."""
    env = TradingEnv(p.validation, COSTS[p.market], bt, episode_length=None)
    obs, _ = env.reset(options={"start": 0})
    targets, counts, done = [], {0: 0, 1: 0, 2: 0}, False
    while not done:
        a = int(model.predict(obs, deterministic=True)[0])
        counts[a] += 1
        targets.append(ACTION_TARGET.get(a, np.nan))
        obs, _, done, _, info = env.step(a)
    targets.append(np.nan)  # last session: no next open
    idx = pd.Index(p.validation.dates, name="session_date")
    return pd.Series(targets, index=idx), {"hold": counts[0], "buy": counts[1], "sell": counts[2],
                                           "env_final_equity": float(info["equity"])}


def evaluate_seeds(p: SymbolPeriods, seeds: list[int], cfg: PPOConfig, bt: BacktestConfig, batch: str):
    """Train and evaluate each seed. Returns (per-seed rows, weights of the median-Sharpe seed)."""
    rows, weights = [], {}
    for seed in seeds:
        model, secs = train_seed(p, seed, cfg, bt)
        w, actions = policy_weights(model, p, bt)
        res = run_backtest(p.validation_bars, w, COSTS[p.market], bt)
        m = performance(res.points, res.costs_paid, res.trades, res.dividends_received, bt.initial_capital)
        path = RL_ROOT / batch / p.symbol.replace("^", "IDX_") / f"ppo_seed{seed}.zip"
        path.parent.mkdir(parents=True, exist_ok=True)
        model.save(path)
        rows.append({"seed": seed, "train_seconds": secs, "actions": actions, "model_path": path.as_posix(),
                     **{k: m[k] for k in ("cagr", "annual_volatility", "sharpe", "sharpe_se", "max_drawdown",
                                          "avg_exposure", "trades", "costs_pct_of_capital")}})
        weights[seed] = w
        log.info("%s seed %d: sharpe %.2f, exposure %.2f, trades %d (%.0fs)", p.symbol, seed,
                 m["sharpe"] or float("nan"), m["avg_exposure"], m["trades"], secs)
    order = sorted(rows, key=lambda r: (r["sharpe"] if r["sharpe"] is not None else -9))
    median = order[len(order) // 2]
    return rows, weights[median["seed"]], median["seed"]


def main(argv: list[str] | None = None) -> int:
    from sqlalchemy import select

    from finsight.backtesting.runner import backtest_symbol, latest_forecast_run
    from finsight.backtesting.strategies import StrategyParams
    from finsight.data.symbols import STARTER_UNIVERSE, get_instrument
    from finsight.db.models import Instrument
    from finsight.db.session import make_engine, make_session_factory
    from finsight.forecasting.store import load_bars
    from finsight.rl.data import build_periods

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--symbols", nargs="+")
    ap.add_argument("--seeds", nargs="+", type=int, default=[0, 1, 2])
    ap.add_argument("--timesteps", type=int, default=100_000)
    ap.add_argument("--forecast-model", default="chronos2", help="for the vol_target_model comparison")
    ap.add_argument("--database-url")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg, bt = PPOConfig(timesteps=args.timesteps), BacktestConfig()
    factory = make_session_factory(make_engine(args.database_url))
    symbols = [get_instrument(s).symbol for s in args.symbols] if args.symbols else [i.symbol for i in STARTER_UNIVERSE]
    with factory() as s:
        bars_all = {i.symbol: load_bars(s, i.symbol)[1] for i in STARTER_UNIVERSE}
    bars_all = {k: v for k, v in bars_all.items() if len(v)}
    batch = str(uuid.uuid4())
    print(f"\nbatch {batch}: PPO, seeds {args.seeds}, {args.timesteps:,} steps each (validation period)")
    print(f"{'symbol':<12}{'seed':>5}{'Sharpe':>8}{'CAGR':>8}{'maxDD':>8}{'expo':>7}{'trades':>7}"
          f"{'  actions hold/buy/sell':>24}")
    for sym in symbols:
        with factory() as s:
            inst = s.scalar(select(Instrument).where(Instrument.symbol == sym))
            run = latest_forecast_run(s, inst.id, args.forecast_model)
        if run is None:
            print(f"{sym:<12}no {args.forecast_model} forecast run (needed for shared boundaries)")
            continue
        vstart = pd.Timestamp(run.boundaries["validation_start"]).date()
        tstart = pd.Timestamp(run.boundaries["test_start"]).date()
        p = build_periods(sym, bars_all, vstart, tstart)
        rows, w, chosen = evaluate_seeds(p, args.seeds, cfg, bt, batch)
        for r in rows:
            a = r["actions"]
            f = lambda v: "   n/a" if v is None else f"{v * 100:7.1f}%"
            print(f"{sym:<12}{r['seed']:>5}{r['sharpe']:>8.2f}{f(r['cagr'])}{f(r['max_drawdown'])}"
                  f"{r['avg_exposure']:>7.2f}{r['trades']:>7}{a['hold']:>10}/{a['buy']}/{a['sell']}")
        sharpes = [r["sharpe"] for r in rows if r["sharpe"] is not None]
        extra = {"ppo": (w, {"algorithm": "PPO (stable-baselines3)", "config": asdict(cfg), "seeds": rows,
                             "selected_seed": chosen, "selection": "median validation Sharpe across seeds",
                             "seed_sharpe_mean": float(np.mean(sharpes)), "seed_sharpe_std": float(np.std(sharpes)),
                             "train_period_end": str(vstart), "features": p.feature_cols})}
        with factory.begin() as s:
            backtest_symbol(s, sym, args.forecast_model, StrategyParams(), bt, batch, extra=extra)
    print("\nPPO is evaluated on the validation period only; the test period stays sealed. Paper trading only.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
