"""Chronos-2 adapter tests with a fake pipeline (no download). An optional live smoke test
runs only when FINSIGHT_LIVE_CHRONOS=1 and the weights are available."""

import os

import numpy as np
import pandas as pd
import pytest
import torch

from finsight.forecasting.chronos2 import CACHE_DIR, Chronos2Config, Chronos2Forecaster
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.targets import make_dataset
from test_models import prepared
from test_forecasting import synthetic_bars


class FakePipeline:
    """Mimics Chronos2Pipeline.predict_quantiles' documented return shapes:
    quantiles: list of (n_variates, prediction_length, n_q); mean: list of (n_variates, prediction_length).
    Forecast = last context value * 0.5 (so tests can check which context was used); quantiles
    deliberately returned out of order to test sorting."""

    def __init__(self):
        self.calls = []

    def predict_quantiles(self, inputs, prediction_length, quantile_levels, batch_size):
        self.calls.append({"inputs": [np.array(x) for x in inputs], "prediction_length": prediction_length,
                           "quantile_levels": quantile_levels})
        qs, means = [], []
        for x in inputs:
            m = float(x[-1]) * 0.5
            qs.append(torch.tensor([[[m + 0.02, m, m - 0.02]]]))  # q90, q50, q10 (wrong order)
            means.append(torch.tensor([[m]]))
        return qs, means


@pytest.fixture
def fake():
    pipe = FakePipeline()
    return pipe, (lambda cfg: (pipe, "cpu"))


def test_uses_documented_call_and_returns_sorted_quantiles(fake):
    pipe, loader = fake
    _, split, history = prepared()
    model = Chronos2Forecaster(Chronos2Config(context_length=200), loader=loader).fit(split.train, history)
    fc = model.predict(split.validation, history)
    call = pipe.calls[0]
    assert call["prediction_length"] == 1 and call["quantile_levels"] == [0.1, 0.5, 0.9]
    assert len(call["inputs"]) == len(split.validation)
    assert (fc.quantiles[0.1] < fc.quantiles[0.5]).all() and (fc.quantiles[0.5] < fc.quantiles[0.9]).all()


def test_context_ends_at_cutoff_and_respects_length(fake):
    pipe, loader = fake
    _, split, history = prepared()
    rows = split.validation.iloc[:5]
    model = Chronos2Forecaster(Chronos2Config(context_length=100), loader=loader).fit(split.train, history)
    fc = model.predict(rows, history)
    for ctx, (_, row) in zip(pipe.calls[0]["inputs"], rows.iterrows()):
        h = history.set_index("session_date")["logret_1"]
        expected = h.loc[:row["session_date"]].to_numpy()[-100:]
        np.testing.assert_allclose(ctx, expected.astype(np.float32))
        assert len(ctx) == 100
    # point forecast is derived from the cutoff's own return, nothing later
    np.testing.assert_allclose(fc.point.to_numpy(), 0.5 * np.array([c[-1] for c in pipe.calls[0]["inputs"]]))


def test_future_history_cannot_change_forecasts(fake):
    pipe, loader = fake
    _, split, history = prepared()
    rows = split.validation.iloc[:10]
    cutoff = rows["session_date"].iloc[-1]
    altered = history.copy()
    altered.loc[altered["session_date"] > cutoff, "logret_1"] = 9.0
    m = Chronos2Forecaster(loader=loader).fit(split.train, history)
    np.testing.assert_allclose(m.predict(rows, history).point.to_numpy(), m.predict(rows, altered).point.to_numpy())


def test_labels_are_never_read(fake):
    _, loader = fake
    _, split, history = prepared()
    poisoned = split.validation.copy()
    poisoned["y"] = 99.0
    m = Chronos2Forecaster(loader=loader).fit(split.train, history)
    np.testing.assert_allclose(m.predict(split.validation, history).point.to_numpy(),
                               m.predict(poisoned, history).point.to_numpy())


def test_horizon_other_than_one_is_rejected(fake):
    _, loader = fake
    bars = synthetic_bars()
    from finsight.forecasting.features import build_features, drop_warmup
    data = make_dataset(bars, drop_warmup(build_features(bars))[0], horizon=3)
    history = data[["session_date", "logret_1"]]
    with pytest.raises(ValueError, match="horizon 1"):
        Chronos2Forecaster(loader=loader).fit(data, history)


def test_too_little_context_is_an_error_not_a_guess(fake):
    _, loader = fake
    _, split, history = prepared()
    m = Chronos2Forecaster(Chronos2Config(min_context=10_000), loader=loader).fit(split.train, history)
    with pytest.raises(ValueError, match="context"):
        m.predict(split.validation, history)


def test_runs_inside_the_shared_evaluation(fake, monkeypatch):
    _, loader = fake

    class Wired(Chronos2Forecaster):
        def __init__(self):
            super().__init__(loader=loader)

    res = evaluate_models(synthetic_bars(), {"chronos2": Wired})
    run = res.runs[0]
    assert run.model_name == "chronos2" and run.metrics["validation"]["n"] > 0
    assert run.params["device"] == "cpu" and run.params["mode"].startswith("zero-shot")
    assert len(run.metrics["walk_forward"]["folds"]) == 5


@pytest.mark.live
@pytest.mark.skipif(os.environ.get("FINSIGHT_LIVE_CHRONOS") != "1",
                    reason="set FINSIGHT_LIVE_CHRONOS=1 to run the real Chronos-2 model")
def test_live_chronos2_smoke():
    _, split, history = prepared()
    rows = split.validation.iloc[:8]
    m = Chronos2Forecaster().fit(split.train, history)
    fc = m.predict(rows, history)
    assert np.isfinite(fc.point).all()
    assert (fc.quantiles[0.1] <= fc.quantiles[0.9]).all()
    assert abs(fc.point).max() < 0.2  # a daily log return, not a price level
    assert CACHE_DIR.exists()


def test_horizon_check_tolerates_gaps_in_history(fake):
    _, loader = fake
    _, split, history = prepared()
    gappy = history.drop(index=history.index[300])  # a row dropped for an incomplete feature
    Chronos2Forecaster(loader=loader).fit(split.train, gappy)  # must not raise
