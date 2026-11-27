"""Forecast replay: models see only data up to the cutoff; scoring is exact."""

from datetime import date

import numpy as np
import pandas as pd
import pytest
import torch

from finsight.forecasting.replay import (LEVELS, ReplayPath, _percentile, plan, random_walk, replay_year,
                                         run_replay, score)


def bars(n=1600, seed=0, start="2018-01-01"):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n).date
    adj = 100 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, n)))
    return pd.DataFrame({"session_date": days, "adj_close": adj})


class FakeChronos:
    """Returns quantiles that are flat at the last context value +/- a constant (log space)."""

    def __init__(self):
        self.contexts = []

    def predict_quantiles(self, inputs, prediction_length, quantile_levels):
        x = np.asarray(inputs[0])
        self.contexts.append(x)
        base = float(x[-1])
        offs = np.linspace(-0.05, 0.05, len(quantile_levels))
        q = np.tile(base + offs, (prediction_length, 1))[None, ...]
        return [torch.tensor(q[0][None, ...])], [torch.tensor([[base] * prediction_length])]


@pytest.fixture
def fake():
    pipe = FakeChronos()
    return pipe, (lambda cfg: (pipe, "cpu"))


def test_default_cutoff_is_last_session_before_month():
    b = bars()
    cut, future, in_month = plan(b, "2023-03")
    assert cut < date(2023, 3, 1) and cut == max(d for d in b["session_date"] if d < date(2023, 3, 1))
    assert future[0] > cut and all(d.month == 3 for d in in_month)


def test_cutoff_must_precede_month_and_month_must_have_data():
    b = bars()
    with pytest.raises(ValueError, match="before the target month"):
        plan(b, "2023-03", cutoff=date(2023, 3, 10))
    with pytest.raises(ValueError, match="no stored sessions"):
        plan(b, "2035-01")


def test_explicit_earlier_cutoff_extends_horizon():
    b = bars()
    _, f_default, _ = plan(b, "2023-03")
    _, f_early, _ = plan(b, "2023-03", cutoff=date(2023, 2, 1))
    assert len(f_early) > len(f_default)


def test_models_never_see_data_after_cutoff(fake):
    pipe, loader = fake
    b = bars()
    r1 = run_replay(b, "X", "2023-03", chronos_loader=loader)
    altered = b.copy()
    altered.loc[altered["session_date"] > r1.cutoff, "adj_close"] *= 3  # wild future
    r2 = run_replay(altered, "X", "2023-03", chronos_loader=loader)
    for p1, p2 in zip(r1.paths, r2.paths):
        for lv in LEVELS:
            np.testing.assert_allclose(p1.quantiles[lv], p2.quantiles[lv])
    # the Chronos context ends exactly at the cutoff price
    assert np.exp(pipe.contexts[0][-1]) == pytest.approx(b.set_index("session_date").loc[r1.cutoff, "adj_close"], rel=1e-5)
    # but the scores do change, because actual outcomes changed
    assert r1.scores["random_walk"]["actual_return"] != r2.scores["random_walk"]["actual_return"]


def test_random_walk_spread_grows_with_sqrt_horizon():
    h = pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.01, 2000))))
    p = random_walk(h, 16)
    w = np.log(p.quantiles[0.9]) - np.log(p.quantiles[0.1])
    assert w[15] / w[0] == pytest.approx(4.0, rel=1e-9)  # sqrt(16) / sqrt(1)
    assert (p.quantiles[0.1] < p.quantiles[0.5]).all() and (p.quantiles[0.5] < p.quantiles[0.9]).all()


def test_score_on_handcrafted_path():
    days = [date(2024, 1, d) for d in (2, 3, 4)]
    q = {lv: np.array([100 + (lv - 0.5) * 20] * 3) for lv in LEVELS}  # 90..110 band, median 100
    path = ReplayPath("m", days, q)
    actual = pd.Series([95.0, 105.0, 120.0], index=days)
    s = score(path, actual, cutoff_price=100.0, in_month=days)
    assert s["month_end_in_80"] is False and s["month_end_percentile"] == 0.95  # above the 90% quantile
    assert s["path_coverage_80"] == pytest.approx(2 / 3)
    assert s["actual_return"] == pytest.approx(0.20) and s["median_forecast_return"] == pytest.approx(0.0)
    assert s["direction_correct"] is None  # a zero median has no direction


def test_percentile_interpolation():
    q = {lv: 100 + (lv - 0.5) * 20 for lv in LEVELS}
    assert _percentile(100.0, q) == pytest.approx(0.5)
    assert _percentile(85.0, q) == 0.05


def test_year_replay_covers_every_month(fake):
    _, loader = fake
    out = replay_year(bars(), "X", 2022, chronos_loader=loader)
    assert {m["month"] for m in out["months"]} == {f"2022-{i:02d}" for i in range(1, 13)}
    assert out["summary"]["random_walk"]["months"] == 12


def test_year_replay_calls_on_result_for_each_month(fake):
    _, loader = fake
    seen = []
    replay_year(bars(), "X", 2022, chronos_loader=loader, on_result=lambda r: seen.append(r.month))
    assert seen == [f"2022-{i:02d}" for i in range(1, 13)]
