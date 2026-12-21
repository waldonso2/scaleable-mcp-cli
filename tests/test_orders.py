"""Preview -> confirm: 15 minutes, one use, unclear outcomes block, nothing is repeated."""

import time
from decimal import Decimal

import pytest

from momentum import config, orders, plan, sc, store

from .conftest import ISINS, etf

AAA = ISINS["AAA"]


@pytest.fixture
def ready(world):
    plan.compute(config.load())
    previews: dict[str, orders.Preview] = {}
    return world, previews, orders.preview("s1", orders.find(AAA, "buy"), previews)


def sent(world) -> list[str]:
    return [c for c in world.calls() if "--confirm" in c]


def test_confirm_once(ready):
    world, previews, key = ready
    assert key.startswith("scb1_")
    assert orders.confirm("s1", key, False, previews) == "sent"
    with pytest.raises(orders.OrderError):
        orders.confirm("s1", key, False, previews)
    with pytest.raises(orders.OrderError, match="schon eine Order"):
        orders.preview("s1", orders.find(AAA, "buy"), previews)
    assert len(sent(world)) == 1
    state = store.load_state()
    assert Decimal(state["managed"][AAA]["shares"]) == plan.holdings()[AAA]["qty"] > 0
    assert state["blocked"][AAA]["status"] == "sent"


def test_other_session_and_expired_preview_are_refused(ready, monkeypatch):
    world, previews, key = ready
    with pytest.raises(orders.OrderError):
        orders.confirm("someone-else", key, False, previews)
    later = time.time() + 15 * 60 + 1
    monkeypatch.setattr(orders.time, "time", lambda: later)
    with pytest.raises(orders.OrderError, match="abgelaufen"):
        orders.confirm("s1", key, False, previews)
    assert not sent(world) and not previews


@pytest.mark.parametrize("mode", [("unclear",), ("unclear", "exit0_error"), ("no_submit_flag",), ("timeout_submit",)])
def test_unclear_outcome_blocks_and_is_never_repeated(ready, monkeypatch, mode):
    world, previews, key = ready
    world.mode(*mode)
    monkeypatch.setattr(sc, "TIMEOUT", 2.0)
    assert orders.confirm("s1", key, False, previews) == "unclear"
    assert len(sent(world)) == 1
    with pytest.raises(orders.OrderError):
        orders.preview("s1", orders.find(AAA, "buy"), previews)
    assert store.load_state()["managed"][AAA]["shares"] == "0"
    with pytest.raises(orders.OrderError, match="ausgeführt"):
        orders.acknowledge(AAA, None)
    orders.acknowledge(AAA, True)
    assert Decimal(store.load_state()["managed"][AAA]["shares"]) > 0
    assert AAA not in store.load_state()["blocked"]


def test_rejected_before_submission_unblocks(ready):
    world, previews, key = ready
    world.mode("expired")
    with pytest.raises(orders.OrderError, match="Nicht ausgeführt"):
        orders.confirm("s1", key, False, previews)
    assert AAA not in store.load_state()["blocked"]


def test_no_sale_without_bot_shares(ready):
    world, previews, _ = ready
    order = {"side": "sell", "isin": AAA, "shares": "5", "ticker": "AAA", "name": "Alpha"}
    key = orders.preview("s1", order, previews)
    world.holdings(etf(), {"isin": AAA, "name": "Alpha", "quantity": 50, "valuation": 5000.0})
    with pytest.raises(orders.OrderError, match="nicht"):
        orders.confirm("s1", key, False, previews)
    assert not sent(world)


def test_buy_then_sell_keeps_the_private_shares(world):
    world.holdings(etf(), {"isin": AAA, "name": "Alpha", "quantity": 3, "valuation": 300.0, "pending_quantity": 0})
    plan.compute(config.load())
    previews: dict[str, orders.Preview] = {}
    orders.confirm("s1", orders.preview("s1", orders.find(AAA, "buy"), previews), False, previews)
    entry = store.load_state()["managed"][AAA]
    held = plan.holdings()[AAA]
    assert plan.bot_quantity(entry, held) == held["qty"] - 3


def test_warning_needs_acknowledgement(world):
    plan.compute(config.load())
    world.mode("ack")
    previews: dict[str, orders.Preview] = {}
    key = orders.preview("s1", orders.find(AAA, "buy"), previews)
    with pytest.raises(orders.OrderError, match="Angemessenheitswarnung"):
        orders.confirm("s1", key, False, previews)
    assert orders.confirm("s1", key, True, previews) == "sent"
    assert sent(world)[0].endswith("--acknowledge-appropriateness-warning --json")


def test_forbidden_is_remembered_and_discard_drops_the_preview(ready):
    world, previews, key = ready
    orders.discard("s1", key, previews)
    assert not previews
    world.mode("forbidden")
    with pytest.raises(orders.OrderError, match="403"):
        orders.preview("s1", orders.find(AAA, "buy"), previews)
    assert store.load_state()["access"]["ok"] is False
    with pytest.raises(orders.OrderError, match="nicht"):
        orders.find("US0000000000", "buy")
