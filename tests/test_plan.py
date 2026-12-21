"""The order list: only the bot's positions are sold, minimum size, sells before buys."""

from decimal import Decimal

import pytest

from momentum import config, plan, sc, store

from .conftest import ISINS, OWN_ETF, etf

CFG = {"min_trade_eur": 25}


def target(ticker: str, weight: float) -> dict[str, object]:
    return {"ticker": ticker, "name": ticker, "isin": ISINS[ticker], "weight": weight}


def position(value: float, qty: int = 10, ticker: str = "") -> dict[str, object]:
    return {"qty": Decimal(qty), "value": value, "name": "x", "ticker": ticker}


def test_sells_come_first_and_small_changes_are_skipped():
    positions = {ISINS["AAA"]: position(800), ISINS["BBB"]: position(490), ISINS["DDD"]: position(300)}
    result = plan.orders(CFG, [target("AAA", 0.5), target("BBB", 0.5), target("CCC", 0.0)], positions, 1000)
    assert [(o["side"], o["isin"]) for o in result] == [("sell", ISINS["DDD"]), ("sell", ISINS["AAA"])]
    assert result[0]["shares"] == "10"  # out of the selection: all of it
    assert result[1]["shares"] == "3"  # 300 EUR over, 80 EUR a share: whole shares only
    assert not any(o["isin"] == ISINS["BBB"] for o in result)  # 10 EUR under the target: below 25 EUR


def test_buys_carry_the_amount():
    result = plan.orders(CFG, [target("AAA", 0.5)], {}, 1000)
    assert result == [{"side": "buy", "isin": ISINS["AAA"], "ticker": "AAA", "name": "AAA", "amount": "500.00",
                       "eur": 500.0, "reason": "unter Zielgewicht"}]


def test_an_unresolved_isin_never_causes_a_sale_of_that_stock():
    targets = [{"ticker": "AAA", "name": "AAA", "isin": None, "weight": 1.0}]
    assert plan.orders(CFG, targets, {ISINS["AAA"]: position(500, ticker="AAA")}, 500) == []


def test_bot_quantity_never_includes_foreign_shares():
    entry = {"shares": "5", "foreign": "3"}
    held = {"qty": Decimal(6)}
    assert plan.bot_quantity(entry, held) == 3  # 3 were there before the bot
    assert plan.bot_quantity(entry, {"qty": Decimal(20)}) == 5  # bought privately later: not the bot's
    assert plan.bot_quantity(entry, None) == 0


def test_plan_never_lists_foreign_holdings_and_keeps_the_month_capital(world):
    with store.locked():
        state = store.load_state()
        state["managed"][ISINS["AAA"]] = {"ticker": "AAA", "shares": "2", "foreign": "3"}
        store.save_state(state)
    world.holdings(etf(), {"isin": ISINS["AAA"], "name": "Alpha", "quantity": 5, "valuation": 500.0},
                   {"isin": ISINS["DDD"], "name": "Delta", "quantity": 7, "valuation": 700.0})
    result = plan.compute(config.load())
    assert OWN_ETF not in str(result["orders"])
    assert not any(o["side"] == "sell" and o["isin"] == ISINS["DDD"] for o in result["orders"])
    assert result["capital"] == pytest.approx(200)  # only the bot's 2 shares
    world.holdings(etf())
    assert plan.reconcile(config.load(), result)["capital"] == pytest.approx(200)


def test_first_plan_uses_the_start_capital(world):
    result = plan.compute(config.load())
    assert result["capital"] == 5000
    assert [o["side"] for o in result["orders"]] == ["buy"] * 4
    assert max(t["weight"] for t in result["targets"]) <= 0.4 + 1e-9


def test_duplicate_isin_is_not_ordered(world):
    with store.locked():
        state = store.load_state()
        state["isins"] = {"AAA": ISINS["AAA"], "BBB": ISINS["AAA"]}
        store.save_state(state)
    result = plan.compute(config.load())
    assert ISINS["AAA"] not in {o["isin"] for o in result["orders"]}


def test_sold_out_positions_are_forgotten(world):
    with store.locked():
        state = store.load_state()
        state["managed"][ISINS["DDD"]] = {"ticker": "DDD", "shares": "0", "foreign": "0"}
        store.save_state(state)
    plan.compute(config.load())
    assert ISINS["DDD"] not in store.load_state()["managed"]


def test_rate_limit_pauses_and_the_background_read_waits(world):
    world.mode("rate_limit")
    with pytest.raises(sc.ScError) as first:
        sc.broker("holdings")
    assert first.value.code == "rate_limited"
    calls = len(world.calls())
    with pytest.raises(sc.ScError) as second:
        sc.broker("holdings")
    assert second.value.code == "paused" and len(world.calls()) == calls  # no call while paused
    assert sc.pause_left() >= 89
    waited = []
    with pytest.raises(sc.ScError):
        plan._read(waited.append, "holdings")
    assert waited and min(waited) >= 89


def test_errors_with_exit_code_zero_are_errors(world):
    world.mode("no_session", "exit0_error")
    with pytest.raises(sc.ScError) as error:
        sc.broker("holdings")
    assert error.value.code == "no_session"


def test_unusable_answers(world, monkeypatch):
    monkeypatch.setenv("MOMENTUM_SC", "/bin/echo")
    with pytest.raises(sc.ScError) as unreadable:
        sc.run("whoami")
    assert unreadable.value.code == "unreadable"
    monkeypatch.setenv("MOMENTUM_SC", "/does/not/exist")
    with pytest.raises(sc.ScError) as missing:
        sc.run("whoami")
    assert missing.value.code == "not_installed"
    assert sc.session()["state"] == "error"
