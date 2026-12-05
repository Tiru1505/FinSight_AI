"""Model registry used by the CLI and the job worker."""

from __future__ import annotations

from finsight.forecasting.baselines import HistoricalMean, Persistence


def model_factories(names: list[str] | None = None) -> dict[str, type]:
    from finsight.forecasting.chronos2 import Chronos2Forecaster
    from finsight.forecasting.lstm import LSTMForecaster  # heavy imports only when needed
    from finsight.forecasting.qwen import QwenPooled
    from finsight.forecasting.xgb import PooledXGBoost, XGBoostForecaster

    all_models = {"persistence": Persistence, "historical_mean": HistoricalMean,
                  "xgboost": XGBoostForecaster, "lstm": LSTMForecaster, "chronos2": Chronos2Forecaster,
                  "xgboost_pooled": PooledXGBoost, "qwen3_pooled": QwenPooled}
    if not names:
        # chronos2 and qwen3_pooled download weights and run for a long time, so they only run when asked for
        return {k: v for k, v in all_models.items() if k not in ("chronos2", "qwen3_pooled")}
    unknown = set(names) - set(all_models)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}; choose from {sorted(all_models)}")
    return {n: all_models[n] for n in names}


MODEL_NAMES = ("persistence", "historical_mean", "xgboost", "lstm", "chronos2", "xgboost_pooled", "qwen3_pooled")
