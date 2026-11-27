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


# ---- date-based splits shared across instruments (Phase 5b) -----------------------------------

@dataclass(frozen=True)
class DateBoundaries:
    validation_start: object  # datetime.date
    test_start: object
    fold_starts: tuple  # walk-forward eval block starts (dates) inside train+validation
    fold_end: object  # exclusive end of the last walk-forward block (= test_start)
    min_train_used: int = 0

    def to_dict(self) -> dict:
        return {"validation_start": str(self.validation_start), "test_start": str(self.test_start),
                "fold_starts": [str(d) for d in self.fold_starts], "min_train_dates": self.min_train_used}


def universe_boundaries(all_dates, cfg: SplitConfig = SplitConfig(), n_folds: int = 5,
                        min_train: int = 250) -> DateBoundaries:
    """Boundaries from the sorted union of cutoff dates of every instrument in the experiment.
    With one instrument this reproduces `chronological_split` / `walk_forward` exactly."""
    dates = sorted(set(all_dates))
    n = len(dates)
    n_train, n_val = int(n * cfg.train), int(n * cfg.validation)
    if n_train < 1 or n_val < 1 or n - n_train - n_val < 1:
        raise ValueError(f"not enough dates ({n}) for a 3-way split")
    dev_n = n_train + n_val
    # Small datasets: cap the initial training window at a third of the dev dates (recorded).
    min_train = min(min_train, dev_n // 3)
    if dev_n < min_train + n_folds:
        raise ValueError(f"not enough dates ({dev_n}) for {n_folds} folds with min_train={min_train}")
    block = (dev_n - min_train) // n_folds
    starts = tuple(dates[min_train + k * block] for k in range(n_folds))
    return DateBoundaries(validation_start=dates[n_train], test_start=dates[dev_n], fold_starts=starts,
                          fold_end=dates[dev_n], min_train_used=min_train)


def split_by_dates(data: pd.DataFrame, b: DateBoundaries, embargo: int = 0) -> Split:
    d = data["session_date"]
    train = data[d < b.validation_start]
    val = data[(d >= b.validation_start) & (d < b.test_start)].iloc[embargo:]
    test = data[d >= b.test_start].iloc[embargo:]
    train, p1 = _purge(train, b.validation_start)
    val, p2 = _purge(val, b.test_start)
    return Split(train=train, validation=val, test=test, purged=p1 + p2,
                 boundaries={"validation_start": str(b.validation_start), "test_start": str(b.test_start)})


def walk_forward_by_dates(dev: pd.DataFrame, b: DateBoundaries):
    """Expanding folds using shared date edges. Yields (fold, train, eval); empty folds skipped."""
    edges = list(b.fold_starts) + [b.fold_end]
    d = dev["session_date"]
    for k in range(len(b.fold_starts)):
        start, end = edges[k], edges[k + 1]
        tr, _ = _purge(dev[d < start], start)
        ev = dev[(d >= start) & (d < end)]
        if len(tr) and len(ev):
            yield k, tr, ev
