"""The strategy models: checking and importing them, the rules they switch on, and the page."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from momentum import cli, ledger, plan, profiles, store, strategy

from .conftest import ISINS, use_model

NORMAL = {"label": "N", "hold_unchanged": True, "fill": True, "fill_max": 0.13, "trim": True, "trim_trigger": 0.2,
          "trim_target": 0.13, "order_fee_eur": 1.0, "min_trade_eur": 0.0, "max_weight": 0.13}


def target(isin: str, weight: float) -> dict[str, object]:
    return {"isin": isin, "ticker": isin, "name": isin, "weight": weight}


def position(qty: int, price: float) -> dict[str, object]:
    return {"qty": Decimal(qty), "value": qty * price, "ticker": "X", "name": "X"}


def test_the_built_in_models_are_the_tested_ones():
    found = profiles.builtin()
    assert set(found) == {"aggressiv", "normal", "defensiv"}
    normal, defensive = profiles.params(found["normal"]), profiles.params(found["defensiv"])
    assert (normal["lookback_months"], normal["rebalance_months"], normal["max_per_sector"]) == (8, 2, 4)
    assert normal["hold_unchanged"] and normal["trim"] and not normal["trailing"]
    assert defensive["trailing"] and defensive["trail_distance"] == 0.25 and defensive["month_end_buy"]
    assert profiles.params(found["aggressiv"])["rebalance_months"] == 6


@pytest.mark.parametrize("wrong", [
    {"label": ""}, {"label": "x", "stop_order": True}, {"label": "x", "signal": {"typ": "kgv"}},
    {"label": "x", "auswahl": {"top_n": 0}}, {"label": "x", "auswahl": {"top_n": True}},
    {"label": "x", "gewichtung": {"max_gewicht": float("nan")}},
    {"label": "x", "kappung": {"ausloeser_gewicht": 0.1, "zielgewicht": 0.2}}, ["x"],
])
def test_a_model_the_app_cannot_follow_is_refused(wrong):
    with pytest.raises(ValueError):
        profiles.normalize(wrong)


def test_import_never_switches_off_the_safety_rules():
    text = json.dumps({"gemeinsam": {"sicherheit": {"freigabe_je_order_durch_mensch": False}},
                       "profile": {"a": {"label": "A"}}})
    with pytest.raises(ValueError, match="Freigabe"):
        profiles.parse(text)
    assert list(profiles.parse('{"label": "Mein Modell Ü"}')) == ["mein-modell-ue"]


def test_new_stocks_are_floored_and_the_rest_goes_to_the_largest_gap():
    prices = {"A": 100.0, "B": 300.0, "C": 90.0}
    wanted = [target("A", 0.13), target("B", 0.13), target("C", 0.13)]
    got, _ = plan.orders(NORMAL, wanted, {}, 2000.0, prices, 2000.0)
    # 13 % are 260 EUR: two of A and C each, B is too dear; a third of neither fits under the cap.
    assert {o["isin"]: o["shares"] for o in got} == {"A": "2", "C": "2"}
    got, _ = plan.orders(NORMAL | {"fill_max": 0.2}, wanted, {}, 2000.0, prices, 2000.0)
    assert {o["isin"]: o["shares"] for o in got} == {"A": "3", "B": "1", "C": "4"}  # fees count against the cap


def test_held_stocks_stay_untouched_until_they_grow_past_the_trigger():
    prices = {"A": 100.0}
    held = {"A": position(3, 100.0)}
    assert plan.orders(NORMAL, [target("A", 0.13)], held, 2000.0, prices, 0.0)[0] == []  # 15 %: left alone
    got, _ = plan.orders(NORMAL, [target("A", 0.13)], {"A": position(5, 100.0)}, 2000.0, prices, 0.0)
    assert [(o["side"], o["shares"], o["reason"]) for o in got] == [("sell", "3", "Kappung")]  # back to 13 %


def test_between_the_dates_only_a_triggered_stop_is_sold():
    held = {"A": position(2, 100.0), "B": position(2, 100.0)}
    got, _ = plan.orders(NORMAL, [target("C", 0.5)], held, 1000.0, {"C": 10.0}, 0.0, buying=False,
                         rebalancing=False, stops=frozenset({"A"}))
    assert [(o["isin"], o["side"]) for o in got] == [("A", "sell")]


def test_rebalancing_dates():
    cfg = {"rebalance_months": 2}
    today = date(2026, 12, 20)
    assert plan.due(cfg, {}, today)
    assert plan.due(cfg, {"rebalanced": "2026-12-15"}, today)  # this one is still being finished
    assert not plan.due(cfg, {"rebalanced": "2026-11-02"}, today)
    assert plan.due(cfg, {"rebalanced": "2026-10-02"}, today)
    assert plan.next_rebalance(cfg, {"rebalanced": "2026-11-02"}) == "01.2027"


def test_the_trailing_stop_triggers_sells_and_is_not_blocked_by_this_months_buy(world, monkeypatch):
    use_model(trailing_stop={"aktiv": True, "abstand": 0.25})
    isin, today = ISINS["AAA"], datetime.now().date()
    state = store.load_state()
    state["managed"][isin] = {"ticker": "AAA", "name": "Alpha", "shares": "3", "since": today.isoformat()}
    state["blocked"][isin] = {"status": "filled", "side": "buy", "booked": True, "month": today.strftime("%Y-%m")}
    store.save_state(state)
    assert isin in ledger.blocked_orders(store.load_state())
    monkeypatch.setattr(strategy, "eur_rates", lambda since: [])
    closes = [(today - timedelta(days=1), 500.0), (today, 100.0)]  # the first is from before the buy
    monkeypatch.setattr(strategy, "closes_eur", lambda *a: closes)
    assert plan.check_stops(plan.params()) == []
    closes.append((today, 70.0))
    assert plan.check_stops(plan.params()) == ["Alpha"]
    assert isin not in ledger.blocked_orders(store.load_state())
    assert plan.check_stops(plan.params()) == []  # told once


def test_the_daily_run_computes_one_plan_a_month(world, monkeypatch):
    computed = []
    monkeypatch.setattr(plan, "compute", lambda cfg: computed.append(1) or {"orders": [], "market_down": False})
    store.save_plan({"date": datetime.now().isoformat(timespec="minutes")})
    assert cli.daily_run() == 0 and not computed
    store.save_plan({"date": "2000-01-01T08:00"})
    assert cli.daily_run() == 0 and computed == [1]


def test_models_page_shows_switches_edits_and_imports(web):
    web.make_plan()
    page = web.get("/modelle").text
    assert all(text in page for text in ("Defensiv", "Trailing-Stop", "S8R2D", "38.947", "25,9 %"))
    web.post("/modelle/aktivieren", key="defensiv")
    assert plan.params()["model"] == "defensiv" and not store.load_plan()

    fields = {"label": "Defensiv", **{f.path: ("ja" if v else "") if f.kind == "bool" else
              str(v * 100 if f.kind == "pct" else v)
              for f in profiles.FIELDS for v in [profiles.params(profiles.every()["defensiv"])[f.key]]}}
    web.post("/modelle/speichern", key="defensiv", **fields)
    assert profiles.every()["defensiv"]["backtest"]  # unchanged rules keep their figures
    web.post("/modelle/speichern", key="defensiv", **fields | {"auswahl.top_n": "15"})
    assert plan.params()["top_n"] == 15 and "backtest" not in profiles.every()["defensiv"]
    web.post("/modelle/speichern", key="defensiv", **fields | {"auswahl.top_n": "x"})
    assert plan.params()["top_n"] == 15
    web.post("/modelle/loeschen", key="defensiv")  # back to the delivered one
    assert plan.params()["top_n"] == 20

    web.post("/modelle/kopieren", key="normal", label="Eigenes")
    web.post("/modelle/import", json=json.dumps({"label": "Neu", "auswahl": {"top_n": 7}}) + " " * 6000)
    assert {"eigenes", "neu"} <= set(profiles.every())
    web.post("/modelle/import", json="{kaputt")
    web.post("/modelle/aktivieren", key="neu")
    web.post("/modelle/loeschen", key="neu")  # the active own model stays
    assert "neu" in profiles.every()


def test_two_depots_must_be_chosen_and_the_choice_is_given_to_sc(web, world):
    (world.dir / "portfolios").write_text("pf-1 pf-2")
    web.make_plan()
    page = web.get("/plan").text
    assert "noch keines gewählt" in page and "Depot 2" in web.get("/einstellungen").text
    assert store.load_plan()["orders"] is None
    web.post("/einstellungen/depot", portfolio="nope")
    assert store.load_state()["portfolio"] is None
    web.post("/einstellungen/depot", portfolio="pf-2")
    web.post("/plan/abgleichen")
    web.wait()
    assert store.load_plan()["orders"] and any("context select --portfolio-id pf-2" in c for c in world.calls())
    state = store.load_state()
    state["managed"][ISINS["AAA"]] = {"ticker": "AAA", "name": "Alpha", "shares": "1"}
    store.save_state(state)
    web.post("/einstellungen/depot", portfolio="pf-1")  # the bot still owns something in the other one
    assert store.load_state()["portfolio"] == "pf-2"


def test_the_model_can_be_switched_on_the_plan_page(web):
    assert 'name="key"' in web.get("/plan").text
    assert web.post("/modelle/aktivieren", key="aggressiv", back="plan").headers["location"] == "/plan"
    assert plan.params()["model"] == "aggressiv"


def test_depots_can_be_loaded_in_the_settings(web, world):
    (world.dir / "portfolios").write_text("pf-1 pf-2")
    web.post("/einstellungen/depots")
    assert [p["id"] for p in store.load_state()["portfolios"]] == ["pf-1", "pf-2"]
    page = web.get("/einstellungen").text
    assert 'name="portfolio"' in page and 'href="/scalable"' in page
