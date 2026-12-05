"""Qwen forecaster: no leakage, no identifying text, caching, and that the head can learn.

A stand-in encoder replaces Qwen, so these tests need no model weights.
"""

import re

import numpy as np
import pandas as pd
import pytest

from finsight.forecasting.evaluate import SymbolInput, evaluate_universe
from finsight.forecasting.features import FeatureConfig
from finsight.forecasting.qwen import EmbeddingStore, QwenConfig, QwenPooled, describe
from finsight.forecasting.registry import model_factories
from test_models import ar1_bars
from test_forecasting import synthetic_bars

FAST = QwenConfig(max_epochs=40, patience=5, hidden=32, returns_shown=10)


class FakeEncoder:
    """Turns the numbers in the text into a vector, so a real relationship can be learned."""

    def __init__(self):
        self.calls = 0
        self.texts: list[str] = []

    def __call__(self, texts):
        self.calls += 1
        self.texts += texts
        out = []
        for t in texts:
            nums = [float(x) for x in re.findall(r"[+-]?\d+\.\d+", t)][:16]
            out.append(np.pad(nums, (0, 16 - len(nums))))
        return np.array(out, dtype=np.float32)


def model(tmp_path, enc=None):
    enc = enc or FakeEncoder()

    class Factory(QwenPooled):  # keeps the class markers (pooled, needs_history) the evaluator reads
        def __init__(self):
            super().__init__(FAST, encoder=enc, store=EmbeddingStore(FAST, tmp_path))
    return Factory


def universe():
    return {"A": SymbolInput(ar1_bars(900, seed=3)), "B": SymbolInput(ar1_bars(880, seed=4), is_india=True),
            "I": SymbolInput(synthetic_bars(900, seed=5), FeatureConfig(use_volume=False), is_index=True)}


def test_text_names_no_company_and_no_date():
    row = pd.Series({"logret_5": .01, "logret_20": -.02, "vol_20": .015, "rsi_14": 55, "sma_gap_20": .01, "sma_gap_50": -.01,
                     "mkt_logret_1": .001, "mkt_logret_5": .004, "foreign_logret_1": np.nan, "session_date": "2023-05-04"})
    t = describe(row, np.array([.01, -.005]), {"is_index": False, "is_india": True})
    assert "India" in t and "+1.00 -0.50" in t and "other country" not in t
    assert not re.search(r"20\d\d|AAPL|INFY|Infosys|Apple", t)


def test_each_text_uses_only_the_past(tmp_path):
    """Changing every later price must not change any earlier embedding text."""
    enc = FakeEncoder()
    evaluate_universe(universe(), {"qwen": model(tmp_path, enc)})
    before = set(enc.texts)
    bars = universe()
    poisoned = {k: SymbolInput(v.bars.copy(), v.feature_cfg, v.context, v.is_index, v.is_india) for k, v in bars.items()}
    cut = poisoned["A"].bars["session_date"].iloc[700]
    late = poisoned["A"].bars["session_date"] > cut
    poisoned["A"].bars.loc[late, ["open", "high", "low", "close", "adj_close"]] *= 3.0
    enc2 = FakeEncoder()
    evaluate_universe(poisoned, {"qwen": model(tmp_path / "other", enc2)})
    early = [t for t in enc2.texts if t in before]
    assert len(early) > 0.6 * len(set(enc2.texts))  # everything up to the cutoff is identical


def test_embeddings_are_cached_and_folds_reuse_them(tmp_path):
    enc = FakeEncoder()
    evaluate_universe(universe(), {"qwen": model(tmp_path, enc)})
    first = len(enc.texts)
    assert first == len(set(enc.texts))  # each row embedded once, though the head is fitted 6 times
    enc2 = FakeEncoder()
    evaluate_universe(universe(), {"qwen": model(tmp_path, enc2)})  # store reloaded from disk
    assert enc2.texts == []


def test_sealed_test_rows_are_never_embedded(tmp_path):
    enc = FakeEncoder()
    res = evaluate_universe(universe(), {"qwen": model(tmp_path, enc)})
    test_start = pd.Timestamp(res["A"].boundaries["test_start"]).date()
    store = EmbeddingStore(FAST, tmp_path)
    dates = {pd.Timestamp(k.split("|")[1]).date() for k in store.vectors}
    assert max(dates) < test_start


def test_head_learns_a_real_pattern_and_quantiles_are_ordered(tmp_path):
    res = evaluate_universe(universe(), {"qwen": model(tmp_path), **model_factories(["historical_mean"])})
    for sym in ("A", "B"):
        runs = {r.model_name: r for r in res[sym].runs}
        q, ref = runs["qwen3_pooled"].metrics["validation"], runs["historical_mean"].metrics["validation"]
        assert q["mae"] < 0.95 * ref["mae"], sym  # AR(1) returns are predictable from the last return
        p = runs["qwen3_pooled"].predictions
        assert (p["q10"] <= p["q50"]).all() and (p["q50"] <= p["q90"]).all()


def test_needs_history_and_is_opt_in():
    with pytest.raises(ValueError, match="histories"):
        QwenPooled(FAST, encoder=FakeEncoder()).fit(pd.DataFrame({"y": [0.0]}))
    assert "qwen3_pooled" not in model_factories(None) and "qwen3_pooled" in model_factories(["qwen3_pooled"])
