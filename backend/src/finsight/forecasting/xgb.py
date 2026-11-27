"""XGBoost on tabular lag/technical features.

- Point forecast: `reg:squarederror` on next-session log return.
- Intervals: one `reg:quantileerror` model with quantile_alpha = (0.1, 0.5, 0.9);
  predicted quantiles are sorted per row so they never cross.
- Early stopping on a purged chronological slice *inside* the training rows; the model is
  then refit on all training rows with the chosen number of rounds. The outer
  validation segment is never used for fitting or stopping.
- Fixed hyperparameters (shallow, regularised trees). No search over validation scores;
  a time-aware search can be added later but must stay inside training/walk-forward data.
- Feature importance (gain) is stored for inspection only. It shows what the trees split
  on, not cause and effect.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb

from finsight.forecasting.base import QUANTILES, Forecast, feature_cols, inner_split

DEFAULT_PARAMS = {
    "tree_method": "hist",
    "max_depth": 3,
    "learning_rate": 0.03,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "min_child_weight": 20,
    "reg_lambda": 1.0,
    "seed": 42,
    "nthread": 4,  # fixed thread count keeps results reproducible across machines
    "device": "cpu",
}


class XGBoostForecaster:
    name = "xgboost"
    version = "1"

    def __init__(self, params: dict | None = None, max_rounds: int = 600, early_stopping: int = 40):
        self.cfg = {**DEFAULT_PARAMS, **(params or {})}
        self.max_rounds = max_rounds
        self.early_stopping = early_stopping
        self._cols: list[str] = []
        self._point: xgb.Booster | None = None
        self._quant: xgb.Booster | None = None
        self._rounds: dict[str, int] = {}

    def _train(self, objective: dict, train: pd.DataFrame) -> tuple[xgb.Booster, int]:
        inner_tr, inner_val = inner_split(train)
        dtr = xgb.DMatrix(inner_tr[self._cols], label=inner_tr["y"])
        dva = xgb.DMatrix(inner_val[self._cols], label=inner_val["y"])
        probe = xgb.train({**self.cfg, **objective}, dtr, num_boost_round=self.max_rounds,
                          evals=[(dva, "inner_val")], early_stopping_rounds=self.early_stopping,
                          verbose_eval=False)
        rounds = int(probe.best_iteration) + 1
        dall = xgb.DMatrix(train[self._cols], label=train["y"])
        return xgb.train({**self.cfg, **objective}, dall, num_boost_round=rounds), rounds

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None):
        self._cols = feature_cols(train)
        self._point, self._rounds["point"] = self._train({"objective": "reg:squarederror"}, train)
        self._quant, self._rounds["quantile"] = self._train(
            {"objective": "reg:quantileerror", "quantile_alpha": np.array(QUANTILES)}, train)
        return self

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast:
        if self._point is None or self._quant is None:
            raise RuntimeError("fit() first")
        d = xgb.DMatrix(rows[self._cols])
        point = self._point.predict(d)
        q = np.sort(np.asarray(self._quant.predict(d)).reshape(len(rows), len(QUANTILES)), axis=1)
        idx = rows.index
        return Forecast(session_date=rows["session_date"], point=pd.Series(point, index=idx),
                        quantiles={a: pd.Series(q[:, i], index=idx) for i, a in enumerate(QUANTILES)})

    def params(self) -> dict:
        gain = self._point.get_score(importance_type="gain") if self._point else {}
        total = sum(gain.values()) or 1.0
        return {
            "hyperparameters": {k: v for k, v in self.cfg.items()},
            "rounds": self._rounds,
            "features": self._cols,
            # list of [feature, share] pairs, largest first (a JSON object's key order is not kept by JSONB)
            "importance_gain_share": [[k, round(v / total, 4)] for k, v in
                                      sorted(gain.items(), key=lambda kv: -kv[1])],
            "importance_caveat": "Split gain shows what the trees used, not causal effect.",
            "library": {"xgboost": xgb.__version__},
        }

    def save(self, directory: Path) -> None:
        self._point.save_model(directory / "point.json")
        self._quant.save_model(directory / "quantiles.json")
        (directory / "meta.json").write_text(json.dumps(
            {"features": self._cols, "rounds": self._rounds, "quantiles": QUANTILES,
             "params": self.cfg}, indent=2, default=str))


class PooledXGBoost(XGBoostForecaster):
    """One XGBoost model trained on the training rows of every symbol in the experiment.

    Target is volatility-scaled: y / vol_20 (vol_20 is known at the cutoff), so symbols with
    different volatility share one scale-free target; forecasts are multiplied back by vol_20.
    Features are the columns common to all symbols plus is_index / is_india flags.
    """

    name = "xgboost_pooled"
    version = "1"
    pooled = True
    vol_col = "vol_20"

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None):
        if self.vol_col not in train.columns:
            raise ValueError(f"pooled model needs the {self.vol_col} feature")
        scaled = train.copy()
        scaled["y"] = train["y"] / train[self.vol_col]
        return super().fit(scaled, history)

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast:
        fc = super().predict(rows, history)
        vol = rows[self.vol_col].to_numpy()
        fc.point = fc.point * vol
        fc.quantiles = {q: s * vol for q, s in fc.quantiles.items()}
        return fc

    def params(self) -> dict:
        return super().params() | {"target_scaling": f"y / {self.vol_col} (multiplied back at prediction)"}
