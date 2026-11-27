"""Model registry used by the CLI and the job worker."""

from __future__ import annotations

from finsight.forecasting.baselines import HistoricalMean, Persistence


def model_factories(names: list[str] | None = None) -> dict[str, type]:
    from finsight.forecasting.chronos2 import Chronos2Forecaster
    from finsight.forecasting.lstm import LSTMForecaster  # heavy imports only when needed
    from finsight.forecasting.xgb import PooledXGBoost, XGBoostForecaster

    all_models = {"persistence": Persistence, "historical_mean": HistoricalMean,
                  "xgboost": XGBoostForecaster, "lstm": LSTMForecaster, "chronos2": Chronos2Forecaster,
                  "xgboost_pooled": PooledXGBoost}
    if not names:
        # chronos2 downloads ~480 MB of weights on first use, so it only runs when asked for
        return {k: v for k, v in all_models.items() if k != "chronos2"}
    unknown = set(names) - set(all_models)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}; choose from {sorted(all_models)}")
    return {n: all_models[n] for n in names}


MODEL_NAMES = ("persistence", "historical_mean", "xgboost", "lstm", "chronos2", "xgboost_pooled")
