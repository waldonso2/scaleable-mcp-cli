"""The settings page and the model's trend filter."""

from importlib.metadata import version

from momentum import config, store, strategy

from .conftest import use_model


def test_a_trend_filter_model_buys_nothing_in_a_falling_market(web, monkeypatch):
    use_model(trendfilter={"aktiv": True})
    monkeypatch.setattr(strategy, "market_up", lambda: False)
    web.make_plan()
    page = web.get("/plan").text
    assert "Trendfilter" in page and not any(o["side"] == "buy" for o in store.load_plan()["orders"])


def test_auto_update_is_off_until_switched_on_and_the_version_is_shown(web):
    marker = config.data_dir() / "auto_update"
    assert f"Version {version('momentum')}" in web.get("/einstellungen").text and not marker.exists()
    web.post("/einstellungen/update", auto="ja")
    assert marker.exists()
    web.post("/einstellungen/update")
    assert not marker.exists()
