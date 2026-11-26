"""Market-data provider boundary.

`MarketDataProvider` is the interface the rest of the pipeline depends on.
`YFinanceProvider` is the first, unofficial implementation (Yahoo Finance via
yfinance, for personal/research/educational use). A licensed provider or a
provider-approved CSV loader can replace it by implementing the same protocol.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Protocol

import pandas as pd

log = logging.getLogger(__name__)


class ProviderError(Exception):
    """Base class for provider failures."""


class TransientProviderError(ProviderError):
    """Network trouble, rate limits, partial outages: worth retrying."""


class PermanentProviderError(ProviderError):
    """Unknown/delisted symbol or an empty response: retrying will not help."""


@dataclass
class FetchResult:
    frame: pd.DataFrame  # provider response exactly as returned
    provider: str
    parameters: dict[str, Any]
    library_versions: dict[str, str]
    attempts: int = 1
    attempt_errors: list[str] = field(default_factory=list)


class MarketDataProvider(Protocol):
    name: str

    def fetch_daily(self, symbol: str, start: date, end_exclusive: date) -> FetchResult: ...


def _classify(exc: Exception) -> ProviderError:
    """Map yfinance/network exceptions onto transient vs permanent."""
    if isinstance(exc, ProviderError):
        return exc
    name = type(exc).__name__
    text = str(exc).lower()
    permanent_names = {"YFTzMissingError", "YFPricesMissingError", "YFTickerMissingError",
                       "YFInvalidPeriodError", "ValueError", "KeyError"}
    if name in permanent_names or "delisted" in text or "no data found" in text:
        return PermanentProviderError(f"{name}: {exc}")
    # YFRateLimitError, requests/curl_cffi connection errors, timeouts, HTTP 5xx...
    return TransientProviderError(f"{name}: {exc}")


def with_retries(
    fn: Callable[[], pd.DataFrame],
    *,
    max_attempts: int = 3,
    base_delay: float = 2.0,
    sleep: Callable[[float], None] = time.sleep,
    label: str = "",
) -> tuple[pd.DataFrame, int, list[str]]:
    """Run `fn`, retrying transient errors with exponential backoff.

    Returns (frame, attempts_used, error_messages). Raises the classified
    ProviderError when attempts are exhausted or the error is permanent.
    """
    errors: list[str] = []
    for attempt in range(1, max_attempts + 1):
        try:
            return fn(), attempt, errors
        except Exception as exc:  # classified and re-raised below; never swallowed
            err = _classify(exc)
            errors.append(f"attempt {attempt}: {err}")
            if isinstance(err, PermanentProviderError) or attempt == max_attempts:
                log.error("%s failed after %d attempt(s): %s", label, attempt, err)
                raise err from exc
            delay = base_delay * 2 ** (attempt - 1)
            log.warning("%s transient error (%s); retrying in %.1fs", label, err, delay)
            sleep(delay)
    raise AssertionError("unreachable")


class YFinanceProvider:
    name = "yahoo_finance_via_yfinance"

    def __init__(self, *, max_attempts: int = 3, base_delay: float = 2.0, timeout: float = 30.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.max_attempts = max_attempts
        self.base_delay = base_delay
        self.timeout = timeout
        self._sleep = sleep

    def fetch_daily(self, symbol: str, start: date, end_exclusive: date) -> FetchResult:
        import yfinance as yf

        # yfinance >=1.x deprecates history(raise_errors=...); this config switch
        # makes errors raise instead of being logged and swallowed.
        yf.config.debug.hide_exceptions = False

        params: dict[str, Any] = {
            "start": start.isoformat(),
            "end": end_exclusive.isoformat(),  # exclusive bound per yfinance docs
            "interval": "1d",
            "auto_adjust": False,  # OHLC split-adjusted (not dividend-adjusted) + separate Adj Close
            "actions": True,  # include Dividends and Stock Splits
            "repair": False,  # never silently patch provider data
            "keepna": False,
            "timeout": self.timeout,
        }

        def call() -> pd.DataFrame:
            frame = yf.Ticker(symbol).history(**params)
            if frame is None or frame.empty:
                raise PermanentProviderError(f"empty response for {symbol} {start}..{end_exclusive}")
            return frame

        frame, attempts, errors = with_retries(
            call, max_attempts=self.max_attempts, base_delay=self.base_delay,
            sleep=self._sleep, label=symbol,
        )
        return FetchResult(
            frame=frame, provider=self.name, parameters=params,
            library_versions={"yfinance": yf.__version__, "pandas": pd.__version__},
            attempts=attempts, attempt_errors=errors,
        )
