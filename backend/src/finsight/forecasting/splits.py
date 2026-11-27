"""Chronological splits with purging and embargo. Never shuffles.

Splits are per instrument, on that instrument's own session dates (India and US
calendars differ; we don't pretend they align).

Purging: a training row whose label is realised on or after the first validation
cutoff (`target_date >= boundary`) is dropped, so no training label overlaps the
validation period. The same applies between validation and test.
Embargo: optionally drop a further `embargo` rows after each boundary.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import pandas as pd


@dataclass(frozen=True)
class SplitConfig:
    train: float = 0.70
    validation: float = 0.15
    test: float = 0.15
    embargo: int = 0

    def __post_init__(self):
        if abs(self.train + self.validation + self.test - 1) > 1e-9:
            raise ValueError("split fractions must sum to 1")

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Split:
    train: pd.DataFrame
    validation: pd.DataFrame
    test: pd.DataFrame
    purged: int
    boundaries: dict[str, str]


def _purge(frame: pd.DataFrame, boundary) -> tuple[pd.DataFrame, int]:
    keep = frame["target_date"] < boundary
    return frame[keep], int((~keep).sum())


def chronological_split(data: pd.DataFrame, cfg: SplitConfig = SplitConfig()) -> Split:
    """`data` from make_dataset: sorted by session_date, has target_date."""
    if not data["session_date"].is_monotonic_increasing:
        raise ValueError("data must be sorted by session_date")
    n = len(data)
    n_train = int(n * cfg.train)
    n_val = int(n * cfg.validation)
    if n_train < 1 or n_val < 1 or n - n_train - n_val < 1:
        raise ValueError(f"not enough rows ({n}) for a 3-way split")

    train = data.iloc[:n_train]
    val = data.iloc[n_train + cfg.embargo:n_train + n_val]
    test = data.iloc[n_train + n_val + cfg.embargo:]
    val_start = data["session_date"].iloc[n_train]
    test_start = data["session_date"].iloc[n_train + n_val]

    train, p1 = _purge(train, val_start)
    val, p2 = _purge(val, test_start)
    return Split(train=train, validation=val, test=test, purged=p1 + p2,
                 boundaries={"validation_start": str(val_start), "test_start": str(test_start)})


def walk_forward(data: pd.DataFrame, n_folds: int = 5, min_train: int = 250, embargo: int = 0):
    """Expanding-window folds over `data` (pass train+validation only, never test).
    Yields (fold, train_frame, eval_frame); each eval block follows its train block."""
    n = len(data)
    if n < min_train + n_folds:
        raise ValueError(f"not enough rows ({n}) for {n_folds} folds with min_train={min_train}")
    block = (n - min_train) // n_folds
    for k in range(n_folds):
        start = min_train + k * block
        end = n if k == n_folds - 1 else start + block
        tr = data.iloc[:start]
        ev = data.iloc[start + embargo:end]
        tr, _ = _purge(tr, data["session_date"].iloc[start])
        yield k, tr, ev
