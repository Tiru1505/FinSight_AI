"""Phase 5 model contract tests: XGBoost and LSTM. Synthetic data only."""

import json

import numpy as np
import pandas as pd
import pytest
import torch
import xgboost as xgb

from finsight.forecasting.base import inner_split
from finsight.forecasting.evaluate import evaluate_models
from finsight.forecasting.features import build_features, drop_warmup
from finsight.forecasting.lstm import LSTMConfig, LSTMForecaster
from finsight.forecasting.registry import model_factories
from finsight.forecasting.splits import chronological_split
from finsight.forecasting.targets import make_dataset
from finsight.forecasting.xgb import XGBoostForecaster
from test_forecasting import synthetic_bars

FAST_LSTM = LSTMConfig(hidden=16, max_epochs=15, patience=4, lookback=20)


def prepared(n=700, bars=None):
    bars = synthetic_bars(n) if bars is None else bars
    data = make_dataset(bars, drop_warmup(build_features(bars))[0])
    split = chronological_split(data)
    history = data[["session_date", *[c for c in data.columns if c not in ("session_date", "target_date", "y")]]]
    return data, split, history


def ar1_bars(n=1100, phi=0.6, seed=3):
    """Synthetic AR(1) returns: tomorrow's return depends on today's, so a model *can* learn."""
    rng = np.random.default_rng(seed)
    r = np.zeros(n)
    for t in range(1, n):
        r[t] = phi * r[t - 1] + rng.normal(0, 0.01)
    bars = synthetic_bars(n)
    close = 100 * np.exp(np.cumsum(r))
    bars["close"] = bars["adj_close"] = close
    bars["open"] = close
    bars["high"] = close * 1.005
    bars["low"] = close * 0.995
    return bars


@pytest.fixture(scope="module")
def xgb_fit():
    data, split, history = prepared()
    return XGBoostForecaster().fit(split.train, history), split, history


@pytest.fixture(scope="module")
def lstm_fit():
    data, split, history = prepared()
    return LSTMForecaster(FAST_LSTM).fit(split.train, history), split, history


# ---- no leakage ----------------------------------------------------------------------

def test_inner_split_is_chronological_and_purged():
    _, split, _ = prepared()
    tr, va = inner_split(split.train)
    assert tr["session_date"].max() < va["session_date"].min()
    assert (pd.to_datetime(tr["target_date"]) < pd.to_datetime(va["session_date"].min())).all()


@pytest.mark.parametrize("fixture", ["xgb_fit", "lstm_fit"])
def test_predictions_ignore_labels_of_predicted_rows(fixture, request):
    model, split, history = request.getfixturevalue(fixture)
    poisoned = split.validation.copy()
    poisoned["y"] = 5.0
    a, b = model.predict(split.validation, history), model.predict(poisoned, history)
    np.testing.assert_allclose(a.point.to_numpy(), b.point.to_numpy())


def test_lstm_window_never_reads_rows_after_cutoff(lstm_fit):
    model, split, history = lstm_fit
    rows = split.validation.iloc[:20]
    cutoff = rows["session_date"].iloc[-1]
    altered = history.copy()
    cols = [c for c in history.columns if c != "session_date"]
    altered.loc[altered["session_date"] > cutoff, cols] = 1e6  # absurd future features
    a, b = model.predict(rows, history), model.predict(rows, altered)
    np.testing.assert_allclose(a.point.to_numpy(), b.point.to_numpy())


def test_lstm_scaler_fitted_on_training_rows_only(lstm_fit):
    model, split, _ = lstm_fit
    col = model._scaler.columns[0]
    assert model._scaler.mean[0] == pytest.approx(split.train[col].mean())


def test_lstm_requires_history():
    _, split, _ = prepared()
    with pytest.raises(ValueError, match="history"):
        LSTMForecaster(FAST_LSTM).fit(split.train)


def test_evaluation_history_contains_no_labels(monkeypatch):
    seen = {}

    class Spy:
        name, version = "spy", "1"

        def fit(self, train, history=None):
            seen["cols"] = set(history.columns)
            self._m = float(train["y"].mean())
            return self

        def predict(self, rows, history=None):
            from finsight.forecasting.base import Forecast
            return Forecast(rows["session_date"], pd.Series(self._m, index=rows.index))

        def params(self):
            return {}

    evaluate_models(synthetic_bars(), {"spy": Spy})
    assert "y" not in seen["cols"] and "target_date" not in seen["cols"]


# ---- reproducibility and output shape ------------------------------------------------

@pytest.mark.parametrize("make", [lambda: XGBoostForecaster(), lambda: LSTMForecaster(FAST_LSTM)])
def test_models_are_reproducible(make):
    _, split, history = prepared()
    a = make().fit(split.train, history).predict(split.validation, history)
    b = make().fit(split.train, history).predict(split.validation, history)
    np.testing.assert_array_equal(a.point.to_numpy(), b.point.to_numpy())
    for q in a.quantiles:
        np.testing.assert_array_equal(a.quantiles[q].to_numpy(), b.quantiles[q].to_numpy())


@pytest.mark.parametrize("fixture", ["xgb_fit", "lstm_fit"])
def test_quantiles_do_not_cross(fixture, request):
    model, split, history = request.getfixturevalue(fixture)
    fc = model.predict(split.validation, history)
    assert (fc.quantiles[0.1] <= fc.quantiles[0.5]).all()
    assert (fc.quantiles[0.5] <= fc.quantiles[0.9]).all()
    assert len(fc.point) == len(split.validation)


def test_lstm_records_training_curve_and_device(lstm_fit):
    p = lstm_fit[0].params()
    assert p["device"] == ("cuda" if torch.cuda.is_available() else "cpu")
    assert len(p["training_curve"]["train"]) == p["epochs_run"] >= p["best_epoch"] + 1
    assert p["inference_ms_per_row"] is None or p["inference_ms_per_row"] >= 0


def test_xgb_importance_and_rounds(xgb_fit):
    p = xgb_fit[0].params()
    assert p["rounds"]["point"] >= 1 and p["rounds"]["quantile"] >= 1
    shares = [s for _, s in p["importance_gain_share"]]
    assert not shares or abs(sum(shares) - 1) < 0.01
    assert shares == sorted(shares, reverse=True)  # ordered list survives JSONB storage
    assert "not causal" in p["importance_caveat"]


# ---- artifacts round-trip --------------------------------------------------------------

def test_xgb_artifacts_reload_to_same_predictions(xgb_fit, tmp_path):
    model, split, history = xgb_fit
    model.save(tmp_path)
    booster = xgb.Booster()
    booster.load_model(tmp_path / "point.json")
    meta = json.loads((tmp_path / "meta.json").read_text())
    reloaded = booster.predict(xgb.DMatrix(split.validation[meta["features"]]))
    np.testing.assert_allclose(reloaded, model.predict(split.validation, history).point.to_numpy(), rtol=1e-6)


def test_lstm_artifacts_reload(lstm_fit, tmp_path):
    model, _, _ = lstm_fit
    model.save(tmp_path)
    state = torch.load(tmp_path / "model.pt")
    assert set(state) == set(model._net.state_dict())
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["scaler"]["columns"] == model._cols


def test_evaluate_saves_artifacts_with_hashes(tmp_path):
    res = evaluate_models(synthetic_bars(), model_factories(["xgboost", "persistence"]), artifact_root=tmp_path)
    by = {r.model_name: r for r in res.runs}
    files = by["xgboost"].artifacts["validation"]["files"]
    assert set(files) == {"point.json", "quantiles.json", "meta.json"}
    assert all(len(h) == 64 for h in files.values())
    assert by["persistence"].artifacts == {}  # nothing to save for a baseline


# ---- models can learn real structure -----------------------------------------------------

def test_models_beat_mean_baseline_when_signal_exists():
    res = evaluate_models(ar1_bars(), model_factories(["historical_mean", "xgboost", "lstm"]), n_folds=3)
    mae = {r.model_name: r.metrics["validation"]["mae"] for r in res.runs}
    assert mae["xgboost"] < 0.9 * mae["historical_mean"], mae
    assert mae["lstm"] < 0.95 * mae["historical_mean"], mae
