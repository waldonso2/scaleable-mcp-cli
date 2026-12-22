"""How the strategy and its variants would have done on monthly closes.

Honest limits, shown on the page: today's S&P 500 members (stocks that dropped out are missing, so every result is
too good), prices in USD, fractions of shares, no taxes, one price a month."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from . import plan as planning
from . import strategy

YEARS = 6
CAPITAL = 10_000.0
INDEX = "%5ESP500TR"  # the S&P 500 including dividends


def months(ticker: str) -> dict[str, float]:
    """{"2025-01": adjusted close}; the running month is left out."""
    now = datetime.now()
    since = int(time.time() - YEARS * 366 * 86400)
    found = {datetime.fromtimestamp(t).strftime("%Y-%m"): c for t, c in strategy.series(ticker, since, "1mo")}
    found.pop(now.strftime("%Y-%m"), None)
    return found


def variants(cfg: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [("Wie eingestellt", cfg),
            ("Ohne Puffer und Toleranzband", cfg | {"sell_rank": cfg["top_n"], "band": 0.0}),
            ("Trendfilter " + ("aus" if cfg.get("trend_filter") else "an"),
             cfg | {"trend_filter": not cfg.get("trend_filter")}),
            ("12 Monate ohne den letzten", cfg | {"lookback_days": 365, "skip_days": 30})]


def _span(days: Any) -> int:
    return round(int(days) / 30.44)


def simulate(prices: dict[str, dict[str, float]], index: dict[str, float], cfg: dict[str, Any],
             first: int) -> dict[str, float]:
    """One month-end after the other: rank, select, trade like the order list does, then earn the next month."""
    calendar = sorted(index)
    back, skip = _span(cfg["lookback_days"]), _span(cfg.get("skip_days", 0))
    fee = float(cfg.get("order_fee_eur", 0))
    held: dict[str, float] = {}
    cash, peak, drawdown, traded, count = CAPITAL, CAPITAL, 0.0, 0.0, 0
    for i in range(first, len(calendar)):
        month, before = calendar[i], calendar[i - 1]
        if i > first:  # what was held over the last month earns that month
            for ticker in held:
                closes = prices[ticker]
                if month in closes and before in closes:
                    held[ticker] *= closes[month] / closes[before]
        equity = cash + sum(held.values())
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
        if i == len(calendar) - 1:
            break
        start, end = calendar[i - back], calendar[i - skip]
        returns = {t: c[end] / c[start] - 1 for t, c in prices.items() if start in c and end in c and month in c}
        ranked = [{"ticker": t, "mom": returns[t], "rank": n}
                  for n, t in enumerate(sorted(returns, key=lambda t: -returns[t]), 1)]
        goals = {r["ticker"]: equity * r["weight"] for r in strategy.select(ranked, set(held), cfg)}
        average = [index[m] for m in calendar[max(0, i - 9): i + 1]]  # 10 month-ends: about 200 days
        buying = not cfg.get("trend_filter") or index[month] >= sum(average) / len(average)
        for ticker in [t for t in held if t not in goals]:
            value = held.pop(ticker)
            cash, traded, count = cash + value - fee, traded + value, count + 1
        for ticker, goal in goals.items():
            value = held.get(ticker, 0.0)
            limit = planning.threshold(cfg, goal) if ticker in held else float(cfg["min_trade_eur"])
            if ticker in held and value - goal >= limit:
                held[ticker], cash = goal, cash + value - goal - fee
                traded, count = traded + value - goal, count + 1
        for ticker, goal in sorted(goals.items(), key=lambda g: -g[1]):
            value = held.get(ticker, 0.0)
            limit = planning.threshold(cfg, goal) if ticker in held else float(cfg["min_trade_eur"])
            amount = min(goal - value, cash - fee)
            if buying and goal - value >= limit and amount >= float(cfg["min_trade_eur"]):
                held[ticker], cash = value + amount, cash - amount - fee
                traded, count = traded + amount, count + 1
    years = max(1, len(calendar) - 1 - first) / 12
    equity = cash + sum(held.values())
    return {"cagr": (equity / CAPITAL) ** (1 / years) - 1, "drawdown": drawdown, "orders": count / years,
            "turnover": traded / 2 / CAPITAL / years}


def run(cfg: dict[str, Any], note: Callable[[str], None] = lambda text: None) -> dict[str, Any]:
    names = strategy.constituents()
    prices: dict[str, dict[str, float]] = {}
    for number, ticker in enumerate(names, 1):
        found = months(ticker)
        if found:
            prices[ticker] = found
        note(f"Kurshistorie {number}/{len(names)}")
        time.sleep(strategy.PAUSE)
    index = months(INDEX)
    if not names or len(prices) < strategy.MIN_COVERAGE * len(names) or len(index) < 36:
        raise strategy.MarketError("Zu wenig Kurshistorie für einen Backtest.")
    tested = variants(cfg)
    # Every variant starts in the same month, so that they are comparable.
    first = max(_span(c["lookback_days"]) for _, c in tested) + 1
    calendar = sorted(index)
    rows = [{"name": name, **simulate(prices, index, variant, first)} for name, variant in tested]
    values = [index[m] for m in calendar[first:]]
    peak, drawdown = 0.0, 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    rows.append({"name": "S&P 500 (mit Dividenden)", "drawdown": drawdown, "orders": 0.0, "turnover": 0.0,
                 "cagr": (values[-1] / values[0]) ** (12 / (len(values) - 1)) - 1})
    return {"date": datetime.now().isoformat(timespec="minutes"), "from": calendar[first], "to": calendar[-1],
            "rows": rows}
