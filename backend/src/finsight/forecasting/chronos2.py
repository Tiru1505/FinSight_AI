"""Amazon Chronos-2, zero-shot, univariate, on the series of daily log returns.

How a forecast for cutoff t is made:
- context = log returns (`logret_1`, i.e. log(adj_close_t / adj_close_{t-1})) for the
  sessions up to and including t, taken from the label-free feature `history`.
  It's indexed by session order: holidays are simply absent, nothing is forward-filled,
  and no regular calendar is invented, so each market keeps its own session sequence.
- `predict_quantiles(prediction_length=1, quantile_levels=[0.1, 0.5, 0.9])` gives
  q10/q50/q90 of the next session's log return; the point forecast is the model's mean.
- Zero-shot: `fit` learns nothing. It only checks the horizon and records the training size.

Verified against chronos-forecasting 2.3.2 (installed source): `Chronos2Pipeline.
from_pretrained(id, revision=, cache_dir=, device_map=, dtype=)` and `predict_quantiles(
inputs: list[1-d array], prediction_length, quantile_levels) -> (quantiles, mean)` with
quantiles shaped (n_variates, prediction_length, n_quantiles).

Limitations: horizon 1 only (multi-step quantiles of a *sum* of returns would need
samples); no covariates yet (a multivariate/covariate run is a separate experiment).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

from finsight.core.config import REPO_ROOT
from finsight.forecasting.base import QUANTILES, Forecast

MODEL_ID = "amazon/chronos-2"
MODEL_REVISION = "29ec3766d36d6f73f0696f85560a422f50e8498c"  # HF commit, pinned for reproducibility
CACHE_DIR = REPO_ROOT / "models" / "hf-cache"  # git-ignored; delete to free ~480 MB


@dataclass(frozen=True)
class Chronos2Config:
    model_id: str = MODEL_ID
    revision: str = MODEL_REVISION
    context_length: int = 1024  # sessions of history fed per forecast (capped by availability)
    min_context: int = 64
    batch_size: int = 64
    device: str = "auto"  # auto | cpu | cuda
    context_column: str = "logret_1"


_PIPELINES: dict[tuple, Any] = {}


def load_pipeline(cfg: Chronos2Config):
    """Load once per process. Downloads weights to CACHE_DIR on first use."""
    import torch
    from chronos import Chronos2Pipeline

    device = "cuda" if cfg.device == "auto" and torch.cuda.is_available() else (
        "cpu" if cfg.device == "auto" else cfg.device)
    key = (cfg.model_id, cfg.revision, device)
    if key not in _PIPELINES:
        _PIPELINES[key] = Chronos2Pipeline.from_pretrained(
            cfg.model_id, revision=cfg.revision, cache_dir=str(CACHE_DIR), device_map=device,
            dtype=torch.float32)
    return _PIPELINES[key], device


class Chronos2Forecaster:
    name = "chronos2"
    version = "1"

    def __init__(self, cfg: Chronos2Config = Chronos2Config(),
                 loader: Callable[[Chronos2Config], tuple[Any, str]] = load_pipeline):
        self.cfg = cfg
        self._loader = loader
        self._device: str | None = None
        self._n_train = 0
        self._latency_ms_per_row: float | None = None
        self._context_used: list[int] = []

    def _check_horizon(self, frame: pd.DataFrame, history: pd.DataFrame) -> None:
        """Every label must be realised at the *next* session (horizon 1): no session in the
        history may lie strictly between a cutoff and its target date. (The history can have
        gaps where a row was dropped for an incomplete context feature, so we don't require
        the target to be the next *history* row.)"""
        hist = np.sort(pd.to_datetime(history["session_date"]).to_numpy())
        cut = pd.to_datetime(frame["session_date"]).to_numpy()
        tgt = pd.to_datetime(frame["target_date"]).to_numpy()
        between = np.searchsorted(hist, tgt, side="left") - np.searchsorted(hist, cut, side="right")
        if (between > 0).any() or (tgt <= cut).any():
            raise ValueError("Chronos2Forecaster supports horizon 1 (next-session return) only")

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None):
        if history is None:
            raise ValueError("Chronos2Forecaster needs the feature history for its context")
        self._check_horizon(train, history)
        self._n_train = len(train)  # zero-shot: nothing is fitted
        return self

    def _contexts(self, rows: pd.DataFrame, history: pd.DataFrame) -> list[np.ndarray]:
        hist = history.sort_values("session_date").reset_index(drop=True)
        pos = pd.Index(hist["session_date"])
        series = hist[self.cfg.context_column].to_numpy(dtype=np.float32)
        out = []
        for d in rows["session_date"].to_numpy():
            p = pos.get_loc(d)
            start = max(0, p + 1 - self.cfg.context_length)
            ctx = series[start:p + 1]  # sessions up to and including the cutoff only
            if len(ctx) < self.cfg.min_context:
                raise ValueError(f"cutoff {d} has only {len(ctx)} sessions of context (< {self.cfg.min_context})")
            if not np.isfinite(ctx).all():
                raise ValueError(f"non-finite context values before {d}")
            out.append(ctx)
        return out

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast:
        if history is None:
            raise ValueError("Chronos2Forecaster needs the feature history for its context")
        contexts = self._contexts(rows, history)
        pipeline, self._device = self._loader(self.cfg)
        t0 = time.perf_counter()
        q_list, mean_list = pipeline.predict_quantiles(
            contexts, prediction_length=1, quantile_levels=list(QUANTILES), batch_size=self.cfg.batch_size)
        self._latency_ms_per_row = round((time.perf_counter() - t0) * 1000 / max(len(rows), 1), 3)
        q = np.stack([np.asarray(t, dtype=np.float64).reshape(-1, len(QUANTILES))[0] for t in q_list])
        mean = np.array([float(np.asarray(m, dtype=np.float64).reshape(-1)[0]) for m in mean_list])
        q = np.sort(q, axis=1)
        self._context_used = [len(c) for c in contexts]
        idx = rows.index
        return Forecast(session_date=rows["session_date"], point=pd.Series(mean, index=idx),
                        quantiles={a: pd.Series(q[:, i], index=idx) for i, a in enumerate(QUANTILES)})

    def params(self) -> dict:
        import chronos  # noqa: F401  (version below)
        from importlib.metadata import version
        return {
            "config": asdict(self.cfg),
            "mode": "zero-shot univariate on next-session log returns",
            "device": self._device or "not loaded",
            "n_train_rows_unused": self._n_train,
            "context_length_used": {"min": min(self._context_used), "max": max(self._context_used)}
            if self._context_used else None,
            "inference_ms_per_row": self._latency_ms_per_row,
            "library": {"chronos-forecasting": version("chronos-forecasting"),
                        "transformers": version("transformers")},
        }
