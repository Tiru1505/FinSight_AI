"""Small PyTorch LSTM over rolling lookback windows of the causal features.

- Input for cutoff t: feature rows t-L+1 .. t from `history` (labels never included),
  standardised with a scaler fitted on training rows only.
- Output: point forecast (MSE head) plus q10/q50/q90 (pinball loss), in target units.
  The target is standardised with training mean/std inside the network and mapped back.
- Seeded and deterministic on CPU. Uses CUDA automatically when available (for example a
  Colab/Kaggle GPU); the device is recorded with the run.
- Early stopping on a purged chronological slice inside the training rows; the best
  epoch's weights are restored. The outer validation segment is never seen in training.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from torch import nn

from finsight.forecasting.base import QUANTILES, Forecast, feature_cols, inner_split
from finsight.forecasting.preprocess import StandardScaler


@dataclass(frozen=True)
class LSTMConfig:
    lookback: int = 30
    hidden: int = 32
    layers: int = 1
    dropout: float = 0.1
    lr: float = 1e-3
    weight_decay: float = 1e-5
    batch_size: int = 64
    max_epochs: int = 60
    patience: int = 8
    seed: int = 42
    device: str = "auto"  # auto | cpu | cuda


class _Net(nn.Module):
    def __init__(self, n_features: int, cfg: LSTMConfig):
        super().__init__()
        self.lstm = nn.LSTM(n_features, cfg.hidden, num_layers=cfg.layers, batch_first=True,
                            dropout=cfg.dropout if cfg.layers > 1 else 0.0)
        self.head = nn.Sequential(nn.Dropout(cfg.dropout), nn.Linear(cfg.hidden, 1 + len(QUANTILES)))

    def forward(self, x):
        out, _ = self.lstm(x)
        return self.head(out[:, -1, :])


def _loss(pred: torch.Tensor, y: torch.Tensor) -> torch.Tensor:
    mse = torch.mean((pred[:, 0] - y) ** 2)
    pin = 0.0
    for i, q in enumerate(QUANTILES):
        diff = y - pred[:, 1 + i]
        pin = pin + torch.mean(torch.maximum(q * diff, (q - 1) * diff))
    return mse + pin / len(QUANTILES)


class LSTMForecaster:
    name = "lstm"
    version = "1"

    def __init__(self, cfg: LSTMConfig = LSTMConfig()):
        self.cfg = cfg
        self.device = torch.device("cuda" if cfg.device == "auto" and torch.cuda.is_available()
                                   else ("cpu" if cfg.device == "auto" else cfg.device))
        self._cols: list[str] = []
        self._scaler: StandardScaler | None = None
        self._y_mean = 0.0
        self._y_std = 1.0
        self._net: _Net | None = None
        self._curve: dict[str, list[float]] = {"train": [], "inner_val": []}
        self._best_epoch = -1
        self._dropped_short = 0
        self._latency_ms_per_row: float | None = None
        self._train_seconds = 0.0

    # -- windows ---------------------------------------------------------------------
    def _windows(self, rows: pd.DataFrame, history: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        """Return (windows, mask). mask[i] is False when row i lacks `lookback` history rows."""
        hist = history.sort_values("session_date").reset_index(drop=True)
        pos = pd.Index(hist["session_date"])
        scaled = self._scaler.transform(hist)
        L = self.cfg.lookback
        out = np.zeros((len(rows), L, len(self._cols)), dtype=np.float32)
        mask = np.zeros(len(rows), dtype=bool)
        for i, d in enumerate(rows["session_date"].to_numpy()):
            p = pos.get_loc(d)
            if p + 1 >= L:
                out[i] = scaled[p + 1 - L:p + 1]  # rows up to and including the cutoff only
                mask[i] = True
        return out, mask

    # -- training --------------------------------------------------------------------
    def _seed(self):
        random.seed(self.cfg.seed)
        np.random.seed(self.cfg.seed)
        torch.manual_seed(self.cfg.seed)
        torch.use_deterministic_algorithms(True, warn_only=True)

    def fit(self, train: pd.DataFrame, history: pd.DataFrame | None = None):
        if history is None:
            raise ValueError("LSTMForecaster needs the feature history for lookback windows")
        t0 = time.perf_counter()
        self._seed()
        self._cols = feature_cols(train)
        self._scaler = StandardScaler.fit(train, self._cols)  # training rows only
        self._y_mean, self._y_std = float(train["y"].mean()), float(train["y"].std() or 1.0)

        inner_tr, inner_val = inner_split(train)

        def tensors(frame):
            x, m = self._windows(frame, history)
            y = ((frame["y"].to_numpy() - self._y_mean) / self._y_std).astype(np.float32)
            return torch.from_numpy(x[m]), torch.from_numpy(y[m]), int((~m).sum())

        xtr, ytr, short_tr = tensors(inner_tr)
        xva, yva, short_va = tensors(inner_val)
        self._dropped_short = short_tr + short_va
        if len(xtr) < self.cfg.batch_size or len(xva) == 0:
            raise ValueError(f"not enough windows to train (train={len(xtr)}, val={len(xva)})")

        net = _Net(len(self._cols), self.cfg).to(self.device)
        opt = torch.optim.Adam(net.parameters(), lr=self.cfg.lr, weight_decay=self.cfg.weight_decay)
        gen = torch.Generator().manual_seed(self.cfg.seed)
        best, best_state, bad = float("inf"), None, 0
        xva_d, yva_d = xva.to(self.device), yva.to(self.device)
        for epoch in range(self.cfg.max_epochs):
            net.train()
            order = torch.randperm(len(xtr), generator=gen)  # shuffles windows, not time inside them
            total = 0.0
            for s in range(0, len(order), self.cfg.batch_size):
                idx = order[s:s + self.cfg.batch_size]
                xb, yb = xtr[idx].to(self.device), ytr[idx].to(self.device)
                opt.zero_grad()
                loss = _loss(net(xb), yb)
                loss.backward()
                nn.utils.clip_grad_norm_(net.parameters(), 1.0)
                opt.step()
                total += loss.item() * len(idx)
            net.eval()
            with torch.no_grad():
                vloss = _loss(net(xva_d), yva_d).item()
            self._curve["train"].append(round(total / len(xtr), 5))
            self._curve["inner_val"].append(round(vloss, 5))
            if vloss < best - 1e-6:
                best, bad, self._best_epoch = vloss, 0, epoch
                best_state = {k: v.detach().clone() for k, v in net.state_dict().items()}
            else:
                bad += 1
                if bad >= self.cfg.patience:
                    break
        net.load_state_dict(best_state)
        net.eval()
        self._net = net
        self._train_seconds = round(time.perf_counter() - t0, 2)
        return self

    def predict(self, rows: pd.DataFrame, history: pd.DataFrame | None = None) -> Forecast:
        if self._net is None:
            raise RuntimeError("fit() first")
        if history is None:
            raise ValueError("LSTMForecaster needs the feature history for lookback windows")
        x, m = self._windows(rows, history)
        if not m.all():
            raise ValueError(f"{int((~m).sum())} rows lack {self.cfg.lookback} sessions of history")
        t0 = time.perf_counter()
        with torch.no_grad():
            out = self._net(torch.from_numpy(x).to(self.device)).cpu().numpy().astype(np.float64)
        self._latency_ms_per_row = round((time.perf_counter() - t0) * 1000 / max(len(rows), 1), 4)
        out = out * self._y_std + self._y_mean
        q = np.sort(out[:, 1:], axis=1)
        idx = rows.index
        return Forecast(session_date=rows["session_date"], point=pd.Series(out[:, 0], index=idx),
                        quantiles={a: pd.Series(q[:, i], index=idx) for i, a in enumerate(QUANTILES)})

    def params(self) -> dict:
        return {
            "config": asdict(self.cfg),
            "device": str(self.device),
            "features": self._cols,
            "best_epoch": self._best_epoch,
            "epochs_run": len(self._curve["train"]),
            "training_curve": self._curve,
            "train_seconds": self._train_seconds,
            "inference_ms_per_row": self._latency_ms_per_row,
            "windows_dropped_for_short_history": self._dropped_short,
            "target_scaling": {"mean": self._y_mean, "std": self._y_std},
            "library": {"torch": torch.__version__},
        }

    def save(self, directory: Path) -> None:
        torch.save(self._net.state_dict(), directory / "model.pt")
        (directory / "meta.json").write_text(json.dumps({
            "config": asdict(self.cfg), "features": self._cols, "scaler": self._scaler.to_dict(),
            "target_scaling": {"mean": self._y_mean, "std": self._y_std}, "quantiles": QUANTILES,
        }, indent=2))
