"""The order list: only the bot's positions are sold, minimum size, sells before buys."""

from decimal import Decimal

import pytest

from momentum import plan, sc, store

from .conftest import ISINS, OWN_ETF, etf

CFG = {"min_trade_eur": 25, "max_weight": 0.6}


def target(ticker: str, weight: float) -> dict[str, object]:
    return {"ticker": ticker, "name": ticker, "isin": ISINS[ticker], "weight": weight}


def position(value: float, qty: int = 10, ticker: str = "") -> dict[str, object]:
    return {"qty": Decimal(qty), "value": value, "name": "x", "ticker": ticker}


PRICES = dict.fromkeys(ISINS.values(), 80.0)


def build(targets, positions, capital, cash=0.0, prices=PRICES, buying=True, **cfg):
    return plan.orders(CFG | cfg, targets, positions, capital, prices, cash, buying)


def test_sells_come_first_and_small_changes_are_skipped():
    positions = {ISINS["AAA"]: position(800), ISINS["BBB"]: position(490), ISINS["DDD"]: position(300)}
    result, _ = build([target("AAA", 0.5), target("BBB", 0.5), target("CCC", 0.0)], positions, 1000)
    assert [(o["side"], o["isin"]) for o in result] == [("sell", ISINS["DDD"]), ("sell", ISINS["AAA"])]
    assert result[0]["shares"] == "10"  # out of the selection: all of it
    assert result[1]["shares"] == "3"  # 300 EUR over, 80 EUR a share: whole shares only
    assert not any(o["isin"] == ISINS["BBB"] for o in result)  # 10 EUR under the target: below 25 EUR


def test_the_band_leaves_small_drifts_alone_and_partial_sales_are_whole_shares():
    positions = {ISINS["AAA"]: position(600)}
    assert build([target("AAA", 0.5)], positions, 1000, band=0.25)[0] == []  # 20 % over: inside the band
    result, _ = build([target("AAA", 0.5)], positions, 1000, band=0.1)
    assert result[0]["shares"] == "1"  # 1.67 shares over the target


def test_buys_are_whole_shares_and_the_money_is_used_but_never_overspent():
    targets = [target("AAA", 0.25), target("BBB", 0.25), target("CCC", 0.25), target("DDD", 0.25)]
    prices = {ISINS["AAA"]: 90.0, ISINS["BBB"]: 60.0, ISINS["CCC"]: 40.0, ISINS["DDD"]: 900.0}
    result, notes = build(targets, {}, 1000, cash=1000, prices=prices, band=0.25, max_weight=0.4)
    counts = {o["ticker"]: int(o["shares"]) for o in result}
    assert counts == {"AAA": 3, "BBB": 5, "CCC": 7}
    assert sum(o["eur"] for o in result) <= 1000
    assert len(notes) == 1 and "DDD" in notes[0]  # one share costs more than its target: said, not bought


def test_buys_never_need_more_than_the_cash_and_the_sales():
    positions = {ISINS["DDD"]: position(400)}
    result, _ = build([target("AAA", 1.0)], positions, 1000, cash=100, max_weight=1.0)
    assert [(o["side"], o["shares"]) for o in result] == [("sell", "10"), ("buy", "6")]  # 500 EUR at 80 EUR


def test_no_buys_in_a_falling_market_or_without_a_price():
    assert build([target("AAA", 0.5)], {}, 1000, cash=1000, buying=False) == ([], [])
    result, notes = build([target("AAA", 0.5)], {}, 1000, cash=1000, prices={})
    assert result == [] and "kein Kurs" in notes[0]


def test_an_unresolved_isin_never_causes_a_sale_of_that_stock():
    targets = [{"ticker": "AAA", "name": "AAA", "isin": None, "weight": 1.0}]
    assert build(targets, {ISINS["AAA"]: position(500, ticker="AAA")}, 500)[0] == []


def test_bot_quantity_never_includes_foreign_shares():
    entry = {"shares": "5", "foreign": "3"}
    held = {"qty": Decimal(6)}
    assert plan.bot_quantity(entry, held) == 3  # 3 were there before the bot
    assert plan.bot_quantity(entry, {"qty": Decimal(20)}) == 5  # bought privately later: not the bot's
    assert plan.bot_quantity(entry, None) == 0


def test_plan_never_lists_foreign_holdings_and_adds_the_accounts_cash(world):
    with store.locked():
        state = store.load_state()
        state["managed"][ISINS["AAA"]] = {"ticker": "AAA", "shares": "2", "foreign": "3"}
        store.save_state(state)
    world.holdings(etf(), {"isin": ISINS["AAA"], "name": "Alpha", "quantity": 5, "valuation": 500.0},
                   {"isin": ISINS["DDD"], "name": "Delta", "quantity": 7, "valuation": 700.0})
    result = plan.compute(plan.params())
    assert OWN_ETF not in str(result["orders"])
    assert not any(o["side"] == "sell" and o["isin"] == ISINS["DDD"] for o in result["orders"])
    assert result["capital"] == pytest.approx(5200)  # the account's cash and only the bot's 2 shares
    world.cash("300", "120")  # less can be spent than is in the account: e.g. an order elsewhere is pending
    again = plan.reconcile(plan.params(), result)
    spent = sum(o["eur"] for o in again["orders"] if o["side"] == "buy")
    assert again["capital"] == pytest.approx(500) and spent <= 120
    world.cash(None, None)
    with pytest.raises(sc.ScError, match="kein Guthaben"):  # unknown is not zero
        plan.reconcile(plan.params(), result)


def test_first_plan_uses_the_cash_of_the_account(world):
    result = plan.compute(plan.params())
    assert result["capital"] == 5000
    assert [o["side"] for o in result["orders"]] == ["buy"] * 4
    assert max(t["weight"] for t in result["targets"]) <= 0.4 + 1e-9
    assert 4600 < sum(o["eur"] for o in result["orders"]) <= 5000
    assert all(o["shares"].isdigit() for o in result["orders"])


def test_duplicate_isin_is_not_ordered(world):
    with store.locked():
        state = store.load_state()
        state["isins"] = {"AAA": ISINS["AAA"], "BBB": ISINS["AAA"]}
        store.save_state(state)
    result = plan.compute(plan.params())
    assert ISINS["AAA"] not in {o["isin"] for o in result["orders"]}


def test_sold_out_positions_are_forgotten(world):
    with store.locked():
        state = store.load_state()
        state["managed"][ISINS["DDD"]] = {"ticker": "DDD", "shares": "0", "foreign": "0"}
        store.save_state(state)
    plan.compute(plan.params())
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


def test_nothing_to_invest_with_no_minimum_order():
    assert build([target("AAA", 0.5)], {}, 0, min_trade_eur=0) == ([], [])
