"""Weighting with the cap, the ranking, ISIN matching."""

import pytest

from momentum import plan, strategy


def test_cap_redistributes_proportionally():
    weights = strategy.cap_weights({"a": 10, **{f"x{i}": 1 for i in range(9)}}, 0.13)
    assert weights["a"] == pytest.approx(0.13)
    assert sum(weights.values()) == pytest.approx(1)
    assert all(weights[f"x{i}"] == pytest.approx(0.87 / 9) for i in range(9))


def test_cap_applies_again_after_redistribution():
    raw = {"a": 50, "b": 14, **{f"x{i}": 4 for i in range(9)}}
    weights = strategy.cap_weights(raw, 0.13)
    assert weights["a"] == pytest.approx(0.13)
    assert weights["b"] == pytest.approx(0.13)
    assert max(weights.values()) <= 0.13 + 1e-9
    assert sum(weights.values()) == pytest.approx(1)


def test_twenty_stocks_never_exceed_13_percent():
    weights = strategy.cap_weights({f"s{i}": (i + 1) ** 2 for i in range(20)}, 0.13)
    assert max(weights.values()) <= 0.13 + 1e-9
    assert sum(weights.values()) == pytest.approx(1)


def test_too_few_stocks_stay_at_the_cap():
    assert strategy.cap_weights({"a": 2, "b": 1}, 0.13) == {"a": 0.13, "b": 0.13}


def test_ranking_takes_the_strongest_and_refuses_thin_data(monkeypatch):
    names = {f"T{i}": f"Name {i}" for i in range(10)}
    monkeypatch.setattr(strategy, "constituents", lambda: names)
    monkeypatch.setattr(strategy, "PAUSE", 0)
    monkeypatch.setattr(strategy, "momentum", lambda t, d, s=0: int(t[1:]) / 10)
    cfg = {"top_n": 3, "lookback_days": 182, "max_weight": 0.5}
    assert [t["ticker"] for t in strategy.select(strategy.ranking(cfg), set(), cfg)] == ["T9", "T8", "T7"]
    monkeypatch.setattr(strategy, "momentum", lambda t, d, s=0: None if t < "T5" else 0.1)
    with pytest.raises(strategy.MarketError):
        strategy.ranking(cfg)


def test_momentum_from_yahoo(monkeypatch):
    import json
    import time

    now = time.time()
    chart = {"chart": {"result": [{"timestamp": [now - 190 * 86400, now - 185 * 86400, now - 86400],
                                   "indicators": {"adjclose": [{"adjclose": [90, 100, 150]}]}}]}}
    monkeypatch.setattr(strategy, "http", lambda url: json.dumps(chart))
    assert strategy.momentum("BRK.B", 182) == pytest.approx(0.5)
    monkeypatch.setattr(strategy, "http", lambda url: "{}")
    assert strategy.momentum("AAA", 182) is None


@pytest.mark.parametrize(("name", "hits", "expected"), [
    ("Apple Inc.", [("US0378331005", "Apple"), ("US0378331005", "Apple Inc")], "US0378331005"),
    ("Apple Inc.", [("US03784Y2000", "Apple Hospitality REIT"), ("US0378331005", "Apple")], None),
    ("Accenture", [("IE00B4BNMY34", "Accenture (A)")], None),
    ("Alphabet Inc. (Class C)", [("US02079K3059", "Alphabet (A)"), ("US02079K1079", "Alphabet (C)")],
     "US02079K1079"),
    ("Apple Inc.", [("US0378331000", "Apple")], None),  # wrong check digit
    ("Apple Inc.", [("US5949181045", "Microsoft")], None),
])
def test_isin_matching_is_careful(name, hits, expected):
    assert plan.match_isin(name, [{"isin": i, "name": n} for i, n in hits]) == expected


def ranked(*tickers: str) -> list[dict[str, object]]:
    return [{"ticker": t, "name": t, "mom": 1 - n / 100, "rank": n} for n, t in enumerate(tickers, 1)]


def test_held_stocks_stay_until_they_drop_below_the_sell_rank():
    cfg = {"top_n": 2, "sell_rank": 4, "max_weight": 1.0}
    names = ranked("A", "B", "C", "D", "E")
    assert [t["ticker"] for t in strategy.select(names, {"D"}, cfg)] == ["A", "D"]  # rank 4: stays
    assert [t["ticker"] for t in strategy.select(names, {"E"}, cfg)] == ["A", "B"]  # rank 5: replaced
    assert [t["ticker"] for t in strategy.select(names, {"B", "C", "D"}, cfg)] == ["B", "C"]  # never more than top_n
    assert sum(t["weight"] for t in strategy.select(names, set(), cfg)) == pytest.approx(1)


def test_momentum_can_leave_out_the_last_days(monkeypatch):
    import time

    now = time.time()
    points = [(int(now - d * 86400), c) for d, c in ((370, 90.0), (366, 100.0), (40, 150.0), (1, 300.0))]
    monkeypatch.setattr(strategy, "series", lambda *a, **k: points)
    assert strategy.momentum("A", 365, 30) == pytest.approx(0.5)
    assert strategy.momentum("A", 365) == pytest.approx(2.0)


def test_trend_filter_reads_the_200_day_average(monkeypatch):
    monkeypatch.setattr(strategy, "series", lambda *a, **k: [(i, 100.0) for i in range(199)] + [(200, 90.0)])
    assert strategy.market_up() is False
    monkeypatch.setattr(strategy, "series", lambda *a, **k: [(i, float(i)) for i in range(250)])
    assert strategy.market_up() is True
    monkeypatch.setattr(strategy, "series", lambda *a, **k: [])
    with pytest.raises(strategy.MarketError):
        strategy.market_up()
