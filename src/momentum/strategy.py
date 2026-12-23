"""S&P 500 top N by price return in euros, weighted by strength, capped per stock and per sector."""

from __future__ import annotations

import bisect
import calendar
import csv
import io
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import date, datetime, timedelta
from datetime import time as time_of_day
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


def constituents() -> dict[str, tuple[str, str]]:
    """{ticker: (name, GICS sector)}."""
    rows = csv.DictReader(io.StringIO(http(CONSTITUENTS)))
    return {row["Symbol"]: (row["Security"], row.get("GICS Sector") or "") for row in rows}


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


def months_before(day: date, months: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def in_euros(points: list[tuple[int, float]], rates: list[tuple[int, float]]) -> list[tuple[date, float]]:
    """Dollar closes divided by the dollar price of a euro of that day (or the last one before)."""
    days = [datetime.fromtimestamp(t).date() for t, _ in rates]
    out = []
    for stamp, close in points:
        day = datetime.fromtimestamp(stamp).date()
        found = bisect.bisect_right(days, day)
        if found:
            out.append((day, close / rates[found - 1][1]))
    return out


def eur_rates(since: date) -> list[tuple[int, float]]:
    rates = series("EURUSD=X", int(datetime.combine(since - timedelta(days=10), time_of_day()).timestamp()))
    if not rates:
        raise MarketError("Kein Euro-Dollar-Kurs - keine Berechnung.")
    return rates


def closes_eur(ticker: str, since: date, rates: list[tuple[int, float]]) -> list[tuple[date, float]]:
    start = int(datetime.combine(since - timedelta(days=10), time_of_day()).timestamp())
    return in_euros(series(ticker, start), rates)


def momentum(ticker: str, months: int, skip_last_month: bool, rates: list[tuple[int, float]]) -> float | None:
    """Return in euros over `months` months up to the last close, None without enough history."""
    points = closes_eur(ticker, months_before(datetime.now().date(), months + 1), rates)
    if not points:
        return None
    day = points[-1][0]
    start = months_before(day, months)
    end = months_before(day, 1) if skip_last_month else day
    base = [c for d, c in points if d <= start]
    last = [c for d, c in points if d <= end]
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
    months = int(cfg["lookback_months"])
    rates = eur_rates(months_before(datetime.now().date(), months + 1))
    returns: dict[str, float] = {}
    for number, ticker in enumerate(names, 1):
        value = momentum(ticker, months, bool(cfg.get("skip_last_month")), rates)
        if value is not None:
            returns[ticker] = value
        progress(number, len(names))
        time.sleep(PAUSE)
    if not names or len(returns) < MIN_COVERAGE * len(names):
        raise MarketError(f"Nur für {len(returns)} von {len(names)} Aktien Kursdaten erhalten - kein Plan erstellt.")
    order = sorted(returns, key=lambda t: -returns[t])
    return [{"ticker": t, "name": names[t][0], "sector": names[t][1], "mom": returns[t], "rank": rank}
            for rank, t in enumerate(order, 1)]


def select(ranked: list[dict[str, Any]], held: set[str], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """The top stocks with their weights, at most `max_per_sector` of one sector. Held stocks stay until they drop
    below `sell_rank` (less turnover); the free places go to the strongest others."""
    top_n, limit = int(cfg["top_n"]), int(cfg.get("max_per_sector", 0))
    keep = max(top_n, int(cfg.get("sell_rank", 0)))
    chosen: list[dict[str, Any]] = []
    sectors: dict[str, int] = {}
    for item in [r for r in ranked[:keep] if r["ticker"] in held] + ranked:
        sector = item.get("sector") or item["ticker"]
        if len(chosen) < top_n and item not in chosen and (not limit or sectors.get(sector, 0) < limit):
            chosen.append(item)
            sectors[sector] = sectors.get(sector, 0) + 1
    chosen.sort(key=lambda r: r["rank"])
    weights = cap_weights({r["ticker"]: max(r["mom"], 1e-6) for r in chosen}, float(cfg["max_weight"]))
    return [r | {"weight": weights[r["ticker"]]} for r in chosen]
