"""Qwen3-0.6B-Base as a frozen reader of recent price moves, with a small trained head.

How a forecast for cutoff t is made:
1. A short text is built from data known at t's close only: the last 30 daily returns and a
   few indicators (volatility, RSI, trend gaps, market moves). No company name, ticker or date
   appears, because Qwen was pretrained on internet text up to about 2025 and could otherwise
   recall what really happened next (look-ahead bias).
2. Qwen reads it once (weights frozen, never updated). The hidden state at a middle layer is
   taken as the text's embedding: middle layers tend to carry more general features than the
   last one, and this halves the compute.
3. A small neural network (the head) is trained on those embeddings to predict the next
   session's log return (point and 10/50/90% quantiles). Like the pooled XGBoost, it learns from
   every symbol at once with the target divided by 20-day volatility.

Embeddings depend only on each row's own past, so they are computed once and cached on disk
(models/qwen-cache/, git-ignored); walk-forward folds only retrain the head. Sealed test rows
are never embedded unless the test set is evaluated.

Why not fine-tune Qwen itself: on this CPU (no CUDA GPU) one pass over the training rows would
take days. Fine-tuning with LoRA on a GPU (Colab/Kaggle) is the natural next experiment.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import torch
from torch import nn

from finsight.core.config import REPO_ROOT
from finsight.forecasting.base import QUANTILES, Forecast, inner_split

log = logging.getLogger("finsight.qwen")
MODEL_ID = "Qwen/Qwen3-0.6B-Base"
MODEL_REVISION = "da87bfb608c14b7cf20ba1ce41287e8de496c0cd"  # HF commit, pinned for reproducibility
HF_CACHE = REPO_ROOT / "models" / "hf-cache"
EMB_CACHE = REPO_ROOT / "models" / "qwen-cache"
PROMPT_VERSION = "p1"


@dataclass(frozen=True)
class QwenConfig:
    model_id: str = MODEL_ID
    revision: str = MODEL_REVISION
    layer: int = 14  # of 28 decoder layers; the rest are not run
    returns_shown: int = 30
    batch_size: int = 16
    hidden: int = 128
    dropout: float = 0.2
    lr: float = 1e-3
    weight_decay: float = 1e-3
    max_epochs: int = 60
    patience: int = 6
    seed: int = 7


def _pct(v: float, digits: int = 2) -> str:
    return f"{v * 100:+.{digits}f}"


def describe(row: pd.Series, recent: np.ndarray, flags: dict) -> str:
    """The text Qwen reads for one cutoff. Uses only values known at the cutoff."""
    kind = "a stock index" if flags.get("is_index") else "a single company's shares"
    place = "India" if flags.get("is_india") else "the United States"
    lines = [f"Daily price data for {kind} traded in {place}.",
             "Daily returns in %, oldest to newest: " + " ".join(_pct(r) for r in recent),
             f"Return over the last 5 days: {_pct(row['logret_5'])}%. Over the last 20 days: {_pct(row['logret_20'])}%.",
             f"Typical daily move over 20 days: {row['vol_20'] * 100:.2f}%. RSI(14): {row['rsi_14']:.0f}.",
             f"Price vs 20-day average: {_pct(row['sma_gap_20'], 1)}%. Vs 50-day average: {_pct(row['sma_gap_50'], 1)}%."]
    if "mkt_logret_1" in row and pd.notna(row.get("mkt_logret_1")):
        lines.append(f"Its market index moved {_pct(row['mkt_logret_1'])}% today and {_pct(row['mkt_logret_5'])}% over 5 days.")
    if "foreign_logret_1" in row and pd.notna(row.get("foreign_logret_1")):
        lines.append(f"The other country's main index last moved {_pct(row['foreign_logret_1'])}%.")
    lines.append("Tomorrow's return will be")
    return "\n".join(lines)


# ---- the frozen encoder ---------------------------------------------------------------------

class QwenEncoder:
    """Loads the first `layer` decoder layers once per process and embeds texts."""

    _cache: dict[tuple, "QwenEncoder"] = {}

    def __init__(self, cfg: QwenConfig):
        from transformers import AutoModel, AutoTokenizer

        self.cfg = cfg
        self.tok = AutoTokenizer.from_pretrained(cfg.model_id, revision=cfg.revision, cache_dir=str(HF_CACHE))
        model = AutoModel.from_pretrained(cfg.model_id, revision=cfg.revision, cache_dir=str(HF_CACHE),
                                          dtype=torch.bfloat16)
        model.layers = model.layers[:cfg.layer]  # later layers are never run
        model.config.num_hidden_layers = cfg.layer
        self.model = model.eval()
        self.tok.padding_side = "right"
        # bfloat16 on all logical cores measured fastest on a Ryzen AI 7 350 (4.1 vs 1.9 rows/s in float32, 8 threads).
        torch.set_num_threads(os.cpu_count() or 8)

    @classmethod
    def get(cls, cfg: QwenConfig) -> "QwenEncoder":
        key = (cfg.model_id, cfg.revision, cfg.layer)
        if key not in cls._cache:
            cls._cache[key] = cls(cfg)
        return cls._cache[key]

    @torch.inference_mode()
    def __call__(self, texts: list[str]) -> np.ndarray:
        enc = self.tok(texts, return_tensors="pt", padding=True)
        out = self.model(**enc).last_hidden_state.float()  # output of layer `cfg.layer`
        mask = enc["attention_mask"].unsqueeze(-1).float()
        last = out[torch.arange(len(texts)), enc["attention_mask"].sum(1) - 1]
        mean = (out * mask).sum(1) / mask.sum(1)
        return torch.cat([last, mean], dim=1).numpy().astype(np.float32)


class EmbeddingStore:
    """Disk cache of embeddings keyed by (symbol, cutoff date, prompt hash)."""

    def __init__(self, cfg: QwenConfig, root: Path = EMB_CACHE):
        tag = f"{cfg.revision[:12]}_L{cfg.layer}_{PROMPT_VERSION}_r{cfg.returns_shown}"
        self.path = root / f"emb_{tag}.npz"
        self.vectors: dict[str, np.ndarray] = {}
        if self.path.exists():
            with np.load(self.path) as z:
                self.vectors = dict(zip(z["keys"].tolist(), z["vecs"]))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.npz")
        keys = list(self.vectors)
        np.savez(tmp, keys=np.array(keys), vecs=np.stack([self.vectors[k] for k in keys]).astype(np.float16))
        tmp.replace(self.path)


def _key(symbol: str, day, text: str) -> str:
    return f"{symbol}|{pd.Timestamp(day).date()}|{hashlib.sha1(text.encode()).hexdigest()[:10]}"


# ---- the trained head -----------------------------------------------------------------------

class _Head(nn.Module):
    def __init__(self, dim: int, hidden: int, dropout: float):
        super().__init__()
        self.net = nn.Sequential(nn.Dropout(dropout), nn.Linear(dim, hidden), nn.GELU(), nn.Dropout(dropout),
                                 nn.Linear(hidden, 1 + len(QUANTILES)))

    def forward(self, x):
        out = self.net(x)
        point, q = out[:, 0], out[:, 1:]
        # Monotone quantiles: q10, then add positive steps.
        q = torch.cat([q[:, :1], q[:, :1] + torch.cumsum(nn.functional.softplus(q[:, 1:]), dim=1)], dim=1)
        return point, q


def _loss(point, q, y):
    levels = torch.tensor(QUANTILES)
    diff = y.unsqueeze(1) - q
    pinball = torch.maximum(levels * diff, (levels - 1) * diff).mean()
    return nn.functional.mse_loss(point, y) + pinball


class QwenPooled:
    """Frozen Qwen3-0.6B-Base embeddings + a small head trained on every symbol's rows."""

    name = "qwen3_pooled"
    version = "1"
    pooled = True
    needs_history = True
    vol_col = "vol_20"

    def __init__(self, cfg: QwenConfig = QwenConfig(), encoder: Callable[[list[str]], np.ndarray] | None = None,
                 store: EmbeddingStore | None = None):
        self.cfg = cfg
        self._encoder = encoder
        self.store = store if store is not None else EmbeddingStore(cfg)
        self._head: _Head | None = None
        self._mu = self._sd = None
        self._epochs = 0
        self._embed_seconds = 0.0
        self._new_embeddings = 0

    # -- texts and embeddings --
    def _texts(self, rows: pd.DataFrame, histories: dict[str, pd.DataFrame]) -> list[tuple[str, str]]:
        prepared = {}
        out = []
        for r in rows[["symbol", "session_date", *[c for c in ("is_index", "is_india") if c in rows]]].itertuples(index=False):
            if r.symbol not in prepared:
                hist = histories[r.symbol].sort_values("session_date").reset_index(drop=True)
                prepared[r.symbol] = (hist, pd.Index(hist["session_date"]), hist["logret_1"].to_numpy(np.float64))
            hist, pos, series = prepared[r.symbol]
            p = pos.get_loc(r.session_date)
            recent = series[max(0, p + 1 - self.cfg.returns_shown):p + 1]  # up to and including the cutoff
            flags = {"is_index": bool(getattr(r, "is_index", 0)), "is_india": bool(getattr(r, "is_india", 0))}
            text = describe(hist.iloc[p], recent, flags)
            out.append((_key(r.symbol, r.session_date, text), text))
        return out

    def _embed(self, rows: pd.DataFrame, histories: dict[str, pd.DataFrame]) -> np.ndarray:
        pairs = self._texts(rows, histories)
        todo = list({k: t for k, t in pairs if k not in self.store.vectors}.items())
        if todo:
            encode = self._encoder or QwenEncoder.get(self.cfg)
            t0 = time.perf_counter()
            bs = self.cfg.batch_size
            for b in range(0, len(todo), bs):
                chunk = todo[b:b + bs]
                for (k, _), v in zip(chunk, encode([t for _, t in chunk])):
                    self.store.vectors[k] = v.astype(np.float16)
                done = b + len(chunk)
                if done % (bs * 50) < bs or done == len(todo):
                    rate = done / (time.perf_counter() - t0)
                    log.info("qwen embeddings %d/%d (%.1f rows/s, about %.0f min left)", done, len(todo), rate,
                             (len(todo) - done) / rate / 60)
                    self.store.save()
            self._embed_seconds += time.perf_counter() - t0
            self._new_embeddings += len(todo)
        return np.stack([self.store.vectors[k] for k, _ in pairs]).astype(np.float32)

    # -- training --
    def fit(self, train: pd.DataFrame, histories: dict[str, pd.DataFrame] | None = None):
        if histories is None or "symbol" not in train.columns:
            raise ValueError("QwenPooled needs per-symbol histories and a symbol column")
        torch.manual_seed(self.cfg.seed)
        np.random.seed(self.cfg.seed)
        inner_tr, inner_val = inner_split(train)
        x_tr, x_val = self._embed(inner_tr, histories), self._embed(inner_val, histories)
        self._mu, self._sd = x_tr.mean(0), x_tr.std(0) + 1e-6
        y_tr = (inner_tr["y"] / inner_tr[self.vol_col]).to_numpy(np.float32)
        y_val = (inner_val["y"] / inner_val[self.vol_col]).to_numpy(np.float32)
        xt, xv = torch.from_numpy((x_tr - self._mu) / self._sd), torch.from_numpy((x_val - self._mu) / self._sd)
        yt, yv = torch.from_numpy(y_tr), torch.from_numpy(y_val)

        head = _Head(xt.shape[1], self.cfg.hidden, self.cfg.dropout)
        opt = torch.optim.AdamW(head.parameters(), lr=self.cfg.lr, weight_decay=self.cfg.weight_decay)
        g = torch.Generator().manual_seed(self.cfg.seed)
        best, best_state, bad = float("inf"), None, 0
        for epoch in range(self.cfg.max_epochs):
            head.train()
            for idx in torch.randperm(len(xt), generator=g).split(256):
                opt.zero_grad()
                loss = _loss(*head(xt[idx]), yt[idx])
                loss.backward()
                opt.step()
            head.eval()
            with torch.no_grad():
                v = float(_loss(*head(xv), yv))
            if v < best - 1e-5:
                best, best_state, bad, self._epochs = v, {k: t.clone() for k, t in head.state_dict().items()}, 0, epoch + 1
            else:
                bad += 1
                if bad >= self.cfg.patience:
                    break
        head.load_state_dict(best_state)
        self._head = head.eval()
        return self

    def predict(self, rows: pd.DataFrame, histories: dict[str, pd.DataFrame] | None = None) -> Forecast:
        if self._head is None:
            raise RuntimeError("fit() first")
        x = torch.from_numpy((self._embed(rows, histories) - self._mu) / self._sd)
        with torch.no_grad():
            point, q = self._head(x)
        vol = rows[self.vol_col].to_numpy()
        idx = rows.index
        return Forecast(session_date=rows["session_date"], point=pd.Series(point.numpy() * vol, index=idx),
                        quantiles={a: pd.Series(q[:, i].numpy() * vol, index=idx) for i, a in enumerate(QUANTILES)})

    def params(self) -> dict:
        from importlib.metadata import version
        return {"config": asdict(self.cfg), "prompt_version": PROMPT_VERSION,
                "mode": "frozen Qwen embeddings (middle layer, last token + mean) + trained MLP head, pooled",
                "target_scaling": f"y / {self.vol_col} (multiplied back at prediction)",
                "anonymised": "no names, tickers or dates in the text (avoids recall of real outcomes)",
                "best_epoch": self._epochs, "new_embeddings": self._new_embeddings,
                "embed_seconds": round(self._embed_seconds, 1), "device": "cpu",
                "library": {"transformers": version("transformers"), "torch": version("torch")}}

    def save(self, directory: Path) -> None:
        torch.save({"head": self._head.state_dict(), "mu": self._mu, "sd": self._sd}, directory / "head.pt")
        (directory / "meta.json").write_text(json.dumps(self.params(), indent=2, default=str))
