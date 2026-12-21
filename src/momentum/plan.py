"""From the ranking and the depot to the order list: ISINs, bot positions, sells first, then buys."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from . import sc, store, strategy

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


def blocked_orders(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Orders that must not be sent again: unclear ones until acknowledged, sent ones until the month ends."""
    month = datetime.now().strftime("%Y-%m")
    return {isin: b for isin, b in state["blocked"].items() if b["status"] == "unclear" or b["month"] == month}


def orders(cfg: dict[str, Any], targets: list[dict[str, Any]], positions: dict[str, dict[str, Any]],
           capital: float) -> list[dict[str, Any]]:
    """Sells first, then buys. Only the bot's positions are ever sold."""
    minimum = float(cfg["min_trade_eur"])
    wanted = {t["isin"]: t for t in targets if t["isin"]}
    unresolved = any(not t["isin"] for t in targets)
    sells: list[dict[str, Any]] = []
    buys: list[dict[str, Any]] = []
    for isin, pos in positions.items():
        if isin not in wanted and not (unresolved and pos["ticker"] in {t["ticker"] for t in targets}):
            sells.append({"side": "sell", "isin": isin, "ticker": pos["ticker"], "name": pos["name"],
                          "shares": _plain(pos["qty"]), "eur": pos["value"], "reason": "nicht mehr in der Auswahl"})
    for isin, target in wanted.items():
        have = positions.get(isin)
        diff = capital * target["weight"] - (have["value"] if have else 0.0)
        base = {"isin": isin, "ticker": target["ticker"], "name": target["name"]}
        if diff >= minimum:
            buys.append(base | {"side": "buy", "amount": f"{diff:.2f}", "eur": diff, "reason": "unter Zielgewicht"})
        elif diff <= -minimum and have:
            price = have["value"] / float(have["qty"])
            shares = min(math.floor(-diff / price), math.floor(have["qty"]))  # whole shares, never more than held
            if shares >= 1:
                sells.append(base | {"side": "sell", "shares": str(shares), "eur": shares * price,
                                     "reason": "über Zielgewicht"})
    return sells + buys


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _read(wait: Callable[[float], None], *args: str) -> dict[str, Any]:
    """A read in the background: on the rate limit wait and read again (orders are never repeated)."""
    for _ in range(3):
        try:
            return sc.broker(*args)
        except sc.ScError as error:
            if error.code not in ("rate_limited", "paused"):
                raise
            wait(sc.pause_left() or sc.MIN_PAUSE)
    return sc.broker(*args)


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
    note("Depot lesen")
    held = holdings()
    with store.locked():
        state = store.load_state()
        state["isins"] = cache | state["isins"]
        for isin in [i for i, e in state["managed"].items() if Decimal(e.get("shares", "0")) <= 0]:
            if isin not in blocked_orders(state):
                del state["managed"][isin]
        store.save_state(state)
    positions = bot_positions(state, held)
    month = datetime.now().strftime("%Y-%m")
    # The capital is fixed per month: a half-executed first month must not shrink it to what is bought so far.
    if plan.get("capital_month") != month:
        plan["capital"] = sum(p["value"] for p in positions.values()) or float(cfg["start_capital_eur"])
        plan["capital_month"] = month
    for target in targets:
        have = positions.get(target["isin"])
        target["target_eur"] = plan["capital"] * target["weight"]
        target["current_eur"] = have["value"] if have else 0.0
    plan["orders"] = orders(cfg, targets, positions, plan["capital"])
    plan["reconciled"] = datetime.now().isoformat(timespec="minutes")
    return plan


def fresh(plan: dict[str, Any]) -> bool:
    """Orders can be previewed only from a list compared with the depot today."""
    return str(plan.get("reconciled") or "")[:10] == datetime.now().date().isoformat()


def compute(cfg: dict[str, Any], note: Callable[[str], None] = lambda text: None) -> dict[str, Any]:
    """New ranking (about 5 minutes), saved even without a Scalable session, then the depot comparison."""
    top = strategy.ranking(cfg, lambda done, total: note(f"Kursdaten {done}/{total}"))
    old = store.load_plan() or {}
    plan = {"date": datetime.now().isoformat(timespec="minutes"), "targets": top, "orders": None,
            "capital": old.get("capital"), "capital_month": old.get("capital_month"), "reconciled": None}
    store.save_plan(plan)
    plan = reconcile(cfg, plan, note)
    store.save_plan(plan)
    store.log("Plan", "Plan berechnet", f"{len(plan['orders'] or [])} Orders, Kapital {plan['capital']:.2f} €")
    return plan
