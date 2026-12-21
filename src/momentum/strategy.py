"""S&P 500 top N by 6-month price return, weighted by strength, capped per stock."""

from __future__ import annotations

import csv
import io
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

CONSTITUENTS = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
MIN_COVERAGE = 0.9  # fewer price histories than this and the ranking would be of the wrong universe
PAUSE = 0.15


class MarketError(Exception):
    pass


def http(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})  # noqa: S310 - constant https
    for wait in (10, 30, 0):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - https only
                text: str = response.read().decode()
            return text
        except urllib.error.HTTPError as error:
            if error.code != 429 or not wait:
                raise
            time.sleep(wait)
    raise MarketError("unreachable")


def constituents() -> dict[str, str]:
    rows = csv.DictReader(io.StringIO(http(CONSTITUENTS)))
    return {row["Symbol"]: row["Security"] for row in rows}


def momentum(ticker: str, lookback_days: int) -> float | None:
    """Total return over the lookback from Yahoo's adjusted closes, None without enough history."""
    start = datetime.now() - timedelta(days=lookback_days)
    since = int((start - timedelta(days=10)).timestamp())
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.replace('.', '-')}"
           f"?period1={since}&period2={int(time.time())}&interval=1d")
    try:
        chart = json.loads(http(url))["chart"]["result"][0]
        stamps, closes = chart["timestamp"], chart["indicators"]["adjclose"][0]["adjclose"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    points = [(t, c) for t, c in zip(stamps, closes, strict=False) if c]
    base = [c for t, c in points if datetime.fromtimestamp(t) <= start]
    return float(points[-1][1] / base[-1] - 1) if base else None


def cap_weights(raw: dict[str, float], cap: float) -> dict[str, float]:
    """Weights proportional to `raw`, none above `cap`; the excess goes to the others, proportionally."""
    weights = {k: v / sum(raw.values()) for k, v in raw.items()}
    capped: set[str] = set()
    while over := {k for k, v in weights.items() if v > cap + 1e-12}:
        capped |= over
        rest = sum(v for k, v in weights.items() if k not in capped)
        if not rest:
            return dict.fromkeys(weights, cap)  # too few stocks to invest everything under the cap
        free = 1 - cap * len(capped)
        weights = {k: cap if k in capped else v / rest * free for k, v in weights.items()}
    return weights


def ranking(cfg: dict[str, Any],
            progress: Callable[[int, int], None] = lambda done, total: None) -> list[dict[str, Any]]:
    names = constituents()
    returns: dict[str, float] = {}
    for number, ticker in enumerate(names, 1):
        value = momentum(ticker, int(cfg["lookback_days"]))
        if value is not None:
            returns[ticker] = value
        progress(number, len(names))
        time.sleep(PAUSE)
    if not names or len(returns) < MIN_COVERAGE * len(names):
        raise MarketError(f"Nur für {len(returns)} von {len(names)} Aktien Kursdaten erhalten - kein Plan erstellt.")
    top = sorted(returns, key=lambda t: -returns[t])[: int(cfg["top_n"])]
    weights = cap_weights({t: max(returns[t], 1e-6) for t in top}, float(cfg["max_weight"]))
    return [{"ticker": t, "name": names[t], "mom": returns[t], "weight": weights[t]} for t in top]
