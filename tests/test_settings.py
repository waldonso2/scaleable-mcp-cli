"""The settings page: what it saves outdates the order list."""

from momentum import plan, store, strategy

from .conftest import use_model


def test_settings_and_capital_outdate_the_order_list(web, monkeypatch):
    web.make_plan()
    web.post("/einstellungen", fractional_sells="ja")
    assert plan.params()["fractional_sells"] is True and store.load_plan()["orders"] is None
    web.post("/einstellungen/kapital", amount="1000,50")
    assert "6.000,50" in web.get("/einstellungen").text
    web.post("/einstellungen/kapital", amount="abc")
    assert store.load_state()["cash"] == "6000.50"
    use_model(trendfilter={"aktiv": True})
    monkeypatch.setattr(strategy, "market_up", lambda: False)
    web.make_plan()
    page = web.get("/plan").text
    assert "Trendfilter" in page and not any(o["side"] == "buy" for o in store.load_plan()["orders"])
