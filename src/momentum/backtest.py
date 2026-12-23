"""How the strategy and its variants would have done on monthly closes.

Honest limits, shown on the page: today's S&P 500 members (stocks that dropped out are missing, so every result is
too good), prices in USD, fractions of shares, no taxes, one price a month."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from . import plan as planning
from . import profiles, strategy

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
    """Every model against the others, the active one first."""
    found = profiles.every()
    keys = sorted(found, key=lambda k: k != cfg.get("model"))
    return [(found[k]["label"], cfg | profiles.params(found[k])) for k in keys]


def _start(cfg: dict[str, Any]) -> int:
    return int(cfg["lookback_months"]) + 1


def _trade(cfg: dict[str, Any], held: dict[str, float], goals: dict[str, float], cash: float, equity: float,
           buying: bool, rebalancing: bool) -> tuple[float, float, int]:
    """Trade `held` towards the goals like the order list does; returns (cash, traded, orders)."""
    fee, smallest = float(cfg.get("order_fee_eur", 0)), max(1.0, float(cfg["min_trade_eur"]))
    traded, count = 0.0, 0

    def move(ticker: str, amount: float) -> None:
        nonlocal cash, traded, count
        held[ticker] = held.get(ticker, 0.0) + amount
        cash, traded, count = cash - amount - fee, traded + abs(amount), count + 1
        if held[ticker] <= 0.01:
            del held[ticker]

    if rebalancing:
        for ticker in list(held):
            value = held[ticker]
            if ticker not in goals:
                move(ticker, -value)
            elif cfg.get("trim") and value > cfg["trim_trigger"] * equity:
                move(ticker, cfg["trim_target"] * equity - value)
            elif not cfg.get("hold_unchanged") and value - goals[ticker] >= planning.threshold(cfg, goals[ticker]):
                move(ticker, goals[ticker] - value)
    if not buying:
        return cash, traded, count
    for ticker, goal in sorted(goals.items(), key=lambda g: -g[1]):
        value = held.get(ticker, 0.0)
        if ticker in held and (cfg.get("hold_unchanged") or goal - value < planning.threshold(cfg, goal)):
            continue
        amount = min(goal - value, cash - fee)
        if amount >= smallest:
            move(ticker, amount)
    if cfg.get("fill"):  # what is left goes to the selection, up to the cap (the plan does this share by share)
        for ticker in sorted(goals, key=lambda t: held.get(t, 0.0) - goals[t]):
            amount = min(cfg["fill_max"] * equity - held.get(ticker, 0.0), cash - fee)
            if amount >= max(smallest, 0.01 * equity):
                move(ticker, amount)
    return cash, traded, count


def simulate(prices: dict[str, dict[str, float]], index: dict[str, float], cfg: dict[str, Any],
             first: int, sectors: dict[str, str] | None = None) -> dict[str, float]:
    """One month-end after the other: rank, select, trade like the order list does, then earn the next month."""
    calendar = sorted(index)
    back, skip = int(cfg["lookback_months"]), int(bool(cfg.get("skip_last_month")))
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
        rebalancing = (i - first) % int(cfg.get("rebalance_months", 1)) == 0
        topping_up = (not rebalancing and cfg.get("month_end_buy")
                      and cash > cfg["min_cash_share"] * equity)
        if not rebalancing and not topping_up:
            continue
        start, end = calendar[i - back], calendar[i - skip]
        returns = {t: c[end] / c[start] - 1 for t, c in prices.items() if start in c and end in c and month in c}
        ranked = [{"ticker": t, "mom": returns[t], "rank": n, "sector": (sectors or {}).get(t, "")}
                  for n, t in enumerate(sorted(returns, key=lambda t: -returns[t]), 1)]
        goals = {r["ticker"]: equity * r["weight"] for r in strategy.select(ranked, set(held), cfg)}
        average = [index[m] for m in calendar[max(0, i - 9): i + 1]]  # 10 month-ends: about 200 days
        buying = not cfg.get("trend_filter") or index[month] >= sum(average) / len(average)
        cash, moved, orders = _trade(cfg, held, goals, cash, equity, buying, rebalancing)
        traded, count = traded + moved, count + orders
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
    first = max(_start(c) for _, c in tested)
    calendar = sorted(index)
    sectors = {ticker: sector for ticker, (_, sector) in names.items()}
    rows = [{"name": name, **simulate(prices, index, variant, first, sectors)} for name, variant in tested]
    values = [index[m] for m in calendar[first:]]
    peak, drawdown = 0.0, 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = max(drawdown, 1 - value / peak)
    rows.append({"name": "S&P 500 (mit Dividenden)", "drawdown": drawdown, "orders": 0.0, "turnover": 0.0,
                 "cagr": (values[-1] / values[0]) ** (12 / (len(values) - 1)) - 1})
    return {"date": datetime.now().isoformat(timespec="minutes"), "from": calendar[first], "to": calendar[-1],
            "rows": rows}
