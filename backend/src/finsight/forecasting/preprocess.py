"""Transforms fitted on training rows only and serialised with each model."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass
class StandardScaler:
    columns: list[str]
    mean: np.ndarray
    std: np.ndarray

    @classmethod
    def fit(cls, frame: pd.DataFrame, columns: list[str]) -> "StandardScaler":
        values = frame[columns].to_numpy(dtype=np.float64)
        std = values.std(axis=0)
        std[std == 0] = 1.0  # constant column: centre only
        return cls(list(columns), values.mean(axis=0), std)

    def transform(self, frame: pd.DataFrame) -> np.ndarray:
        return ((frame[self.columns].to_numpy(dtype=np.float64) - self.mean) / self.std).astype(np.float32)

    def to_dict(self) -> dict:
        return {"columns": self.columns, "mean": self.mean.tolist(), "std": self.std.tolist()}

    @classmethod
    def from_dict(cls, d: dict) -> "StandardScaler":
        return cls(d["columns"], np.asarray(d["mean"]), np.asarray(d["std"]))
