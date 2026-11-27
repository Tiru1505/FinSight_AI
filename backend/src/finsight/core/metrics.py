"""Small in-process request metrics (no external dependency).

Per route template and status class: request count, error count and latency percentiles
from a bounded reservoir. Exposed at GET /ops/metrics (admin only). Counters reset when the
process restarts; for long-term monitoring, ship the JSON request logs to a log service.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

import numpy as np

_RESERVOIR = 500
_started = time.time()
_lock = threading.Lock()
_counts: dict[tuple[str, str], int] = defaultdict(int)
_latency: dict[str, deque] = defaultdict(lambda: deque(maxlen=_RESERVOIR))


def record(route: str, method: str, status: int, ms: float) -> None:
    key = f"{method} {route}"
    with _lock:
        _counts[(key, f"{status // 100}xx")] += 1
        _latency[key].append(ms)


def snapshot() -> dict:
    with _lock:
        routes = {}
        for (key, cls), n in _counts.items():
            r = routes.setdefault(key, {"requests": 0, "by_status": {}})
            r["requests"] += n
            r["by_status"][cls] = n
        for key, lat in _latency.items():
            if lat and key in routes:
                a = np.fromiter(lat, dtype=float)
                routes[key]["latency_ms"] = {"p50": round(float(np.percentile(a, 50)), 1),
                                             "p95": round(float(np.percentile(a, 95)), 1),
                                             "max": round(float(a.max()), 1), "sample": len(a)}
        total = sum(r["requests"] for r in routes.values())
        errors = sum(n for (_, cls), n in _counts.items() if cls == "5xx")
    return {"uptime_s": round(time.time() - _started), "requests": total, "server_errors": errors,
            "routes": dict(sorted(routes.items()))}


def reset() -> None:  # tests
    with _lock:
        _counts.clear()
        _latency.clear()
