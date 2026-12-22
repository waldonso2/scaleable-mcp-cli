"""From the ranking and the depot to the order list: ISINs, bot positions, sells first, then buys."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from . import config, ledger, sc, store, strategy

_LEGAL = {"inc", "corp", "corporation", "company", "co", "plc", "ltd", "limited", "holdings", "holding", "group",
          "the", "and", "nv", "sa", "ag", "class"}


def valid_isin(isin: str) -> bool:
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
        return False
    digits = "".join(str(int(c, 36)) for c in isin)
    total = sum(sum(divmod(int(d) * (2 if i % 2 else 1), 10)) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def _share_class(name: str) -> str:
    found = re.search(r"\(\s*(?:class\s+)?([a-c])\s*\)|\bclass\s+([a-c])\b", name.lower())
    return (found.group(1) or found.group(2)) if found else ""


def _words(name: str) -> list[str]:
    plain = re.sub(r"\(.*?\)", " ", name.lower()).replace("'", "")
    return [w for w in re.findall(r"[a-z0-9]+", plain) if w not in _LEGAL and len(w) + (w == "3m") > 1]


def match_isin(name: str, hits: list[dict[str, Any]]) -> str | None:
    """The one search hit that is clearly this company, else None: a wrong ISIN would buy the wrong stock."""
    wanted, share_class = _words(name), _share_class(name)
    found = set()
    for hit in hits:
        other, isin = str(hit.get("name") or ""), str(hit.get("isin") or "")
        words = _words(other)
        shorter = min(len(words), len(wanted))
        if (shorter and words[:shorter] == wanted[:shorter] and _share_class(other) == share_class
                and valid_isin(isin)):
            found.add(isin)
    american = {i for i in found if i.startswith("US")}
    pick = american if len(american) == 1 else found
    return pick.pop() if len(pick) == 1 else None


def holdings() -> dict[str, dict[str, Any]]:
    """{isin: {name, qty, value}} from `sc broker holdings`."""
    result = sc.broker("holdings")
    if not isinstance(result.get("items"), list):
        raise sc.ScError("unreadable", "Antwort ohne Bestandsliste (items) - bitte Protokoll prüfen.")
    out = {}
    for item in result["items"]:
        isin, qty, value = item.get("isin"), item.get("quantity"), item.get("valuation")
        if not isin or qty is None:
            continue
        if value is None:
            raise sc.ScError("unreadable", f"Kein Wert (valuation) für {isin} - ohne ihn kein Plan.")
        out[str(isin)] = {"name": str(item.get("name") or isin), "qty": Decimal(str(qty)), "value": float(value)}
    return out


def bot_quantity(entry: dict[str, Any], held: dict[str, Any] | None) -> Decimal:
    """Never more than the bot bought, and never the shares that were there before its first buy."""
    if held is None:
        return Decimal(0)
    free: Decimal = held["qty"] - Decimal(entry.get("foreign", "0"))
    return max(Decimal(0), min(Decimal(entry.get("shares", "0")), free))


def bot_positions(state: dict[str, Any], held: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out = {}
    for isin, entry in state["managed"].items():
        qty = bot_quantity(entry, held.get(isin))
        if qty > 0:
            position = held[isin]
            out[isin] = {"qty": qty, "value": position["value"] * float(qty / position["qty"]),
                         "name": position["name"], "ticker": entry.get("ticker", "")}
    return out


def params() -> dict[str, Any]:
    """config.json, overridden by what was set on the page Einstellungen."""
    return config.load() | store.load_settings()


def threshold(cfg: dict[str, Any], target: float) -> float:
    """How far a held position may be off its target before an order is worth it."""
    return max(float(cfg["min_trade_eur"]), float(cfg.get("band", 0)) * target)


def buy_shares(cfg: dict[str, Any], wanted: list[dict[str, Any]], available: float,
               capital: float) -> dict[str, int]:
    """Whole shares per ISIN: first each target rounded down, then one more share at a time for the position that
    is furthest below, as long as it stays within the band and the cap and the money lasts.
    `wanted`: {isin, price, target (EUR), value (held, EUR)}."""
    shares: dict[str, int] = {}
    for item in sorted(wanted, key=lambda w: -w["target"]):
        count = min(math.floor((item["target"] - item["value"]) / item["price"]),
                    math.floor(available / item["price"]))
        shares[item["isin"]] = max(0, count)
        available -= shares[item["isin"]] * item["price"]
    ceiling = 1 + float(cfg.get("band", 0))
    while True:
        best, best_fill = None, 0.0
        for item in wanted:
            after = item["value"] + (shares[item["isin"]] + 1) * item["price"]
            fill = after / item["target"]
            # Rounding to the nearest share is fine even without a band.
            near = after - item["target"] <= item["price"] / 2
            if (item["price"] <= available and (fill <= ceiling or near)
                    and after <= float(cfg["max_weight"]) * capital and (best is None or fill < best_fill)):
                best, best_fill = item, fill
        if best is None:
            return shares
        shares[best["isin"]] += 1
        available -= best["price"]


def orders(cfg: dict[str, Any], targets: list[dict[str, Any]], positions: dict[str, dict[str, Any]],
           capital: float, prices: dict[str, float], cash: float,
           buying: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
    """Sells first, then buys, plus what could not be bought and why. Only the bot's positions are ever sold."""
    wanted = {t["isin"]: t for t in targets if t["isin"]}
    unresolved = any(not t["isin"] for t in targets)
    sells: list[dict[str, Any]] = []
    for isin, pos in positions.items():
        if isin not in wanted and not (unresolved and pos["ticker"] in {t["ticker"] for t in targets}):
            sells.append({"side": "sell", "isin": isin, "ticker": pos["ticker"], "name": pos["name"],
                          "shares": _plain(pos["qty"]), "eur": pos["value"], "reason": "nicht mehr in der Auswahl"})
    buys: list[dict[str, Any]] = []
    notes: list[str] = []
    for isin, target in wanted.items():
        have = positions.get(isin)
        goal = capital * target["weight"]
        value = have["value"] if have else 0.0
        limit = threshold(cfg, goal) if have else float(cfg["min_trade_eur"])
        if have and value - goal >= limit:
            price = value / float(have["qty"])
            step = Decimal("0.000001") if cfg.get("fractional_sells") else Decimal(1)
            shares = min(Decimal(str((value - goal) / price)), have["qty"]).quantize(step, rounding=ROUND_DOWN)
            if shares > 0:
                sells.append({"side": "sell", "isin": isin, "ticker": target["ticker"], "name": target["name"],
                              "shares": _plain(shares), "eur": float(shares) * price, "reason": "über Zielgewicht"})
        elif buying and goal > value and goal - value >= limit:
            if isin not in prices:
                notes.append(f"{target['ticker']}: kein Kurs in Euro - nicht eingeplant.")
                continue
            buys.append({"isin": isin, "ticker": target["ticker"], "name": target["name"], "price": prices[isin],
                         "target": goal, "value": value})
    counts = buy_shares(cfg, buys, cash + sum(o["eur"] for o in sells), capital)
    bought = []
    for item in buys:
        count = counts[item["isin"]]
        if count:
            bought.append({"side": "buy", "isin": item["isin"], "ticker": item["ticker"], "name": item["name"],
                           "shares": str(count), "eur": round(count * item["price"], 2),
                           "reason": "unter Zielgewicht"})
        else:
            notes.append(f"{item['ticker']}: 1 Stück kostet {item['price']:.2f} €, offen sind "
                         f"{item['target'] - item['value']:.2f} € - nicht gekauft.")
    return sells + bought, notes


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _read(wait: Callable[[float], None], *args: str, call: Callable[..., dict[str, Any]] | None = None
          ) -> dict[str, Any]:
    """A read in the background: on the rate limit wait and read again (orders are never repeated)."""
    call = call or sc.broker
    for _ in range(3):
        try:
            return call(*args)
        except sc.ScError as error:
            if error.code not in ("rate_limited", "paused"):
                raise
            wait(sc.pause_left() or sc.MIN_PAUSE)
    return call(*args)


def quotes(isins: list[str], wait: Callable[[float], None] = time.sleep) -> dict[str, float]:
    """{isin: ask price in EUR} from `sc quotes`; an ISIN without a usable quote is left out."""
    if not isins:
        return {}
    answer = _read(wait, "quotes", "--isin", ",".join(isins), call=sc.run)
    out = {}
    for item in answer.get("items") or []:
        quote = item.get("quote") or {}
        if item.get("status") == "ok" and quote.get("currency") == "EUR" and float(quote.get("ask_price") or 0) > 0:
            out[str(item.get("isin"))] = float(quote["ask_price"])
    return out


def reconcile(cfg: dict[str, Any], plan: dict[str, Any], note: Callable[[str], None] = lambda text: None,
              wait: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Compare the plan's targets with the depot. Needs a Scalable session."""
    with store.locked():
        cache = dict(store.load_state()["isins"])
    targets = plan["targets"]
    for number, target in enumerate(targets, 1):
        note(f"ISIN suchen {number}/{len(targets)}")
        isin = cache.get(target["ticker"])
        if not isin:
            hits = _read(wait, "search", re.sub(r"\(.*?\)", "", target["name"]).strip()).get("items") or []
            isin = match_isin(target["name"], hits)
            target["candidates"] = [{"isin": h.get("isin"), "name": h.get("name")} for h in hits[:8]
                                    if valid_isin(str(h.get("isin") or ""))]
            if isin:
                cache[target["ticker"]] = isin
        target["isin"] = isin
    # Two tickers on one ISIN (share classes) cannot both be right.
    seen = [t["isin"] for t in targets if t["isin"]]
    for target in targets:
        if target["isin"] and seen.count(target["isin"]) > 1:
            cache.pop(target["ticker"], None)
            target["isin"] = None
    note("Ausführungen prüfen")
    ledger.settle(cfg, lambda *args: _read(wait, *args))
    note("Depot lesen")
    held = holdings()
    with store.locked():
        state = store.load_state()
        state["isins"] = cache | state["isins"]
        for isin in [i for i, e in state["managed"].items() if Decimal(e.get("shares", "0")) <= 0]:
            if isin not in ledger.blocked_orders(state):
                del state["managed"][isin]
        store.save_state(state)
    positions = bot_positions(state, held)
    blocked = ledger.blocked_orders(state)
    money = float(ledger.cash(state, cfg))
    capital = max(0.0, sum(p["value"] for p in positions.values()) + money)
    pending = sum(float(b.get("eur", 0)) for b in blocked.values() if ledger.is_open(b) and b["side"] == "buy")
    for target in targets:
        have = positions.get(target["isin"])
        target["target_eur"] = capital * target["weight"]
        target["current_eur"] = have["value"] if have else 0.0
    note("Kurse abfragen")
    prices = quotes([t["isin"] for t in targets if t["isin"] and t["isin"] not in blocked], wait)
    # A stock with an order this month is left alone: its open order must not be sent twice.
    open_targets = [t | {"isin": None} if t["isin"] in blocked else t for t in targets]
    free = {i: p for i, p in positions.items() if i not in blocked}
    plan["orders"], plan["notes"] = orders(cfg, open_targets, free, capital, prices, max(0.0, money - pending),
                                           not plan.get("market_down"))
    plan["capital"], plan["cash"] = capital, money
    plan["reconciled"] = datetime.now().isoformat(timespec="minutes")
    return plan


def fresh(plan: dict[str, Any]) -> bool:
    """Orders can be previewed only from a list compared with the depot today."""
    return str(plan.get("reconciled") or "")[:10] == datetime.now().date().isoformat()


def compute(cfg: dict[str, Any], note: Callable[[str], None] = lambda text: None) -> dict[str, Any]:
    """New ranking (about 5 minutes), saved even without a Scalable session, then the depot comparison."""
    ranked = strategy.ranking(cfg, lambda done, total: note(f"Kursdaten {done}/{total}"))
    down = bool(cfg.get("trend_filter")) and not strategy.market_up()
    state = store.load_state()
    held = {e.get("ticker", "") for e in state["managed"].values() if Decimal(e.get("shares", "0")) > 0}
    plan: dict[str, Any] = {"date": datetime.now().isoformat(timespec="minutes"), "market_down": down,
                            "targets": strategy.select(ranked, held, cfg), "orders": None, "notes": [],
                            "reconciled": None}
    store.save_plan(plan)
    plan = reconcile(cfg, plan, note)
    store.save_plan(plan)
    store.log("Plan", "Plan berechnet", f"{len(plan['orders'] or [])} Orders, Kapital {plan['capital']:.2f} €")
    return plan
