"""Synthetic, clearly fake provider frames shaped like yfinance output.

These are NOT market observations. They exist only so tests never depend on Yahoo.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from finsight.data.provider import FetchResult


@pytest.fixture(autouse=True)
def _no_external_ai(monkeypatch):
    """Tests must never call Gemini (cost, network, flakiness), even if .env holds a real key."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("FINSIGHT_LLM_PROVIDER", "mock")
    monkeypatch.setenv("FINSIGHT_EMBEDDINGS", "hashing")
    # Most tests exercise features, not sign-in; auth tests switch this to "required" explicitly.
    monkeypatch.setenv("FINSIGHT_AUTH", "disabled")
    monkeypatch.delenv("FINSIGHT_API_KEY", raising=False)
    for name in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "FINSIGHT_ADMIN_EMAILS", "FINSIGHT_PUBLIC_URL",
                 "FINSIGHT_GOOGLE_SIGNUP", "MASSIVE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("FINSIGHT_API_DOCS", raising=False)  # the production image sets it to false
    monkeypatch.delenv("FINSIGHT_COOKIE_SECURE", raising=False)


def make_yf_frame(start: str = "2024-01-02", periods: int = 30, tz: str = "America/New_York",
                  seed: int = 0, adj: bool = True) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range(start, periods=periods, tz=tz, name="Date")
    close = 100 + rng.normal(0, 1, periods).cumsum()
    open_ = close + rng.normal(0, 0.5, periods)
    high = np.maximum(open_, close) + 1
    low = np.minimum(open_, close) - 1
    frame = pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                          "Volume": rng.integers(1_000, 10_000, periods),
                          "Dividends": 0.0, "Stock Splits": 0.0}, index=idx)
    if adj:
        frame.insert(4, "Adj Close", close * 0.99)
    return frame


class FakeProvider:
    """Returns canned frames or raises canned errors per symbol."""

    name = "fake_provider"

    def __init__(self, responses: dict):
        self.responses = responses
        self.calls: list[tuple[str, date, date]] = []

    def fetch_daily(self, symbol, start, end_exclusive):
        self.calls.append((symbol, start, end_exclusive))
        value = self.responses[symbol]
        if isinstance(value, Exception):
            raise value
        return FetchResult(frame=value, provider=self.name, parameters={"fake": True},
                           library_versions={"fake": "0"})


@pytest.fixture
def yf_frame():
    return make_yf_frame()
