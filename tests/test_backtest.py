"""The backtest on fabricated monthly closes, and the pages for it and the settings."""

from momentum import backtest, plan, store, strategy

from .conftest import use_model

CFG = {"top_n": 2, "sell_rank": 3, "band": 0.25, "max_weight": 0.6, "min_trade_eur": 25, "lookback_months": 6,
       "trend_filter": False, "order_fee_eur": 1.0}
MONTHS = [f"{2022 + n // 12}-{n % 12 + 1:02d}" for n in range(48)]


def rising(rate: float) -> dict[str, float]:
    return {m: 100 * (1 + rate) ** n for n, m in enumerate(MONTHS)}


def test_the_strongest_stocks_earn_and_every_order_costs():
    prices = {"A": rising(0.03), "B": rising(0.02), "C": rising(0.0)}
    result = backtest.simulate(prices, rising(0.01), CFG, 7)
    assert 0.25 < result["cagr"] < 0.45 and result["drawdown"] < 0.01
    assert 0 < result["orders"] < 4  # band and buffer: nothing to do month after month
    expensive = backtest.simulate(prices, rising(0.01), CFG | {"order_fee_eur": 200.0}, 7)
    assert expensive["cagr"] < result["cagr"]


def test_the_trend_filter_stops_buying_in_a_falling_market():
    prices = {"A": rising(0.03), "B": rising(0.02)}
    result = backtest.simulate(prices, rising(-0.02), CFG | {"trend_filter": True}, 7)
    assert result["cagr"] == 0 and result["orders"] == 0


def test_run_compares_the_variants_with_the_index(world, monkeypatch):
    monkeypatch.setattr(backtest, "months", lambda t: rising({"AAA": 0.03, "BBB": 0.02}.get(t, 0.01)))
    result = backtest.run(plan.params())
    assert result["rows"][0]["name"] == "Test" and len(result["rows"]) == 5  # 4 models and the index
    assert result["to"] == MONTHS[-1]


def test_backtest_page(web, monkeypatch):
    monkeypatch.setattr(backtest, "months", lambda t: rising(0.01))
    assert web.post("/backtest").status_code == 303
    web.wait()
    assert "S&amp;P 500 (mit Dividenden)" in web.get("/backtest").text
    monkeypatch.setattr(backtest, "months", lambda t: {})
    web.post("/backtest")
    web.wait()
    assert "Zu wenig Kurshistorie" in web.get("/backtest").text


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
