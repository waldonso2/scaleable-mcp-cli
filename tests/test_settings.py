"""The settings page and the model's trend filter."""

from momentum import store, strategy

from .conftest import use_model


def test_a_trend_filter_model_buys_nothing_in_a_falling_market(web, monkeypatch):
    use_model(trendfilter={"aktiv": True})
    monkeypatch.setattr(strategy, "market_up", lambda: False)
    web.make_plan()
    page = web.get("/plan").text
    assert "Trendfilter" in page and not any(o["side"] == "buy" for o in store.load_plan()["orders"])
