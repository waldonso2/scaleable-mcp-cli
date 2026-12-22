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


def series(ticker: str, since: int, interval: str = "1d") -> list[tuple[int, float]]:
    """(time, adjusted close) from Yahoo, oldest first; empty if there is nothing usable."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker.replace('.', '-')}"
           f"?period1={since}&period2={int(time.time())}&interval={interval}")
    try:
        chart = json.loads(http(url))["chart"]["result"][0]
        stamps, closes = chart["timestamp"], chart["indicators"]["adjclose"][0]["adjclose"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return []
    return [(t, float(c)) for t, c in zip(stamps, closes, strict=False) if c]


def momentum(ticker: str, lookback_days: int, skip_days: int = 0) -> float | None:
    """Total return from `lookback_days` ago to `skip_days` ago, None without enough history."""
    now = datetime.now()
    start, end = now - timedelta(days=lookback_days), now - timedelta(days=skip_days)
    points = series(ticker, int((start - timedelta(days=10)).timestamp()))
    base = [c for t, c in points if datetime.fromtimestamp(t) <= start]
    last = [c for t, c in points if not skip_days or datetime.fromtimestamp(t) <= end]
    return last[-1] / base[-1] - 1 if base and last else None


def market_up() -> bool:
    """Is the S&P 500 above its 200-day average? No answer is an error, never a guess."""
    closes = [c for _, c in series("%5EGSPC", int((datetime.now() - timedelta(days=330)).timestamp()))]
    if len(closes) < 200:
        raise MarketError("Keine Indexdaten für den Trendfilter - kein Plan erstellt.")
    return closes[-1] >= sum(closes[-200:]) / 200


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
    """Every stock of the index with its momentum, strongest first."""
    names = constituents()
    returns: dict[str, float] = {}
    for number, ticker in enumerate(names, 1):
        value = momentum(ticker, int(cfg["lookback_days"]), int(cfg.get("skip_days", 0)))
        if value is not None:
            returns[ticker] = value
        progress(number, len(names))
        time.sleep(PAUSE)
    if not names or len(returns) < MIN_COVERAGE * len(names):
        raise MarketError(f"Nur für {len(returns)} von {len(names)} Aktien Kursdaten erhalten - kein Plan erstellt.")
    order = sorted(returns, key=lambda t: -returns[t])
    return [{"ticker": t, "name": names[t], "mom": returns[t], "rank": rank} for rank, t in enumerate(order, 1)]


def select(ranked: list[dict[str, Any]], held: set[str], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """The top stocks with their weights. Held stocks stay until they drop below `sell_rank` (less turnover);
    the free places go to the strongest others."""
    top_n = int(cfg["top_n"])
    keep = max(top_n, int(cfg.get("sell_rank", top_n)))
    chosen = [r for r in ranked[:keep] if r["ticker"] in held][:top_n]
    chosen += [r for r in ranked if r not in chosen][: top_n - len(chosen)]
    chosen.sort(key=lambda r: r["rank"])
    weights = cap_weights({r["ticker"]: max(r["mom"], 1e-6) for r in chosen}, float(cfg["max_weight"]))
    return [r | {"weight": weights[r["ticker"]]} for r in chosen]
