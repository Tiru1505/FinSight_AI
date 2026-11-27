"""Model registry used by the CLI and the job worker."""

from __future__ import annotations

from finsight.forecasting.baselines import HistoricalMean, Persistence


def model_factories(names: list[str] | None = None) -> dict[str, type]:
    from finsight.forecasting.lstm import LSTMForecaster  # heavy imports only when needed
    from finsight.forecasting.xgb import XGBoostForecaster

    all_models = {"persistence": Persistence, "historical_mean": HistoricalMean,
                  "xgboost": XGBoostForecaster, "lstm": LSTMForecaster}
    if not names:
        return all_models
    unknown = set(names) - set(all_models)
    if unknown:
        raise ValueError(f"unknown models: {sorted(unknown)}; choose from {sorted(all_models)}")
    return {n: all_models[n] for n in names}


MODEL_NAMES = ("persistence", "historical_mean", "xgboost", "lstm")
