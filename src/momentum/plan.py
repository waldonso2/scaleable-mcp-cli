"""From the ranking and the depot to the order list: ISINs, bot positions, sells first, then buys."""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from . import config, ledger, profiles, sc, store, strategy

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


def load_portfolios(wait: Callable[[float], None] = time.sleep) -> list[dict[str, str]]:
    """The depots of the account. Scalable names none of them, so each is described by what is in it."""
    found = [str(p["portfolio_id"]) for p in _read(wait, "portfolios").get("portfolios") or [] if p.get("portfolio_id")]
    out = []
    for number, identifier in enumerate(found, 1):
        label = f"Depot {number} (…{identifier[-5:]})"
        if len(found) > 1:
            items = _read(wait, "holdings", "--portfolio-id", identifier).get("items") or []
            value = sum(float(i.get("valuation") or 0) for i in items)
            names = ", ".join(str(i.get("name") or i.get("isin")) for i in items[:3])
            label += f": {len(items)} Positionen, {value:,.0f} €".replace(",", ".") if items else ": leer"
            label += f" - {names}" if names else ""
        out.append({"id": identifier, "label": label[:120]})
    with store.locked():
        store.save_state(store.load_state() | {"portfolios": out})
    return out


def choose_portfolio(identifier: str) -> None:
    """Orders go to this depot from now on. Not while the bot owns something in another one."""
    with store.locked():
        state = store.load_state()
        if identifier not in {p["id"] for p in state["portfolios"]}:
            raise ValueError("Unbekanntes Depot.")
        if identifier == state["portfolio"]:
            return
        owns = any(Decimal(e.get("shares", "0")) > 0 for e in state["managed"].values())
        if state["portfolio"] and (owns or any(map(ledger.is_open, state["blocked"].values()))):
            raise ValueError("Der Bot hat im jetzigen Depot noch Positionen oder offene Orders - erst verkaufen "
                             "bzw. klären, dann wechseln.")
        store.save_state(state | {"portfolio": identifier, "stops": {}, "rebalanced": None})
    store.log("Depot", "gewählt", f"…{identifier[-5:]}")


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
    """config.json, the active model's rules, and what was set on the page Einstellungen."""
    key = profiles.active_key()
    model = profiles.every()[key]
    cfg = config.load() | profiles.params(model) | {"model": key, "model_label": model["label"]}
    return cfg


def due(cfg: dict[str, Any], state: dict[str, Any], today: date) -> bool:
    """Is this a rebalancing date? The first one, then every N months; for a week it stays one, to finish it."""
    last = state.get("rebalanced")
    if not last:
        return True
    before = date.fromisoformat(last)
    months = (today.year - before.year) * 12 + today.month - before.month
    return (today - before).days <= 7 or months >= int(cfg.get("rebalance_months", 1))


def next_rebalance(cfg: dict[str, Any], state: dict[str, Any]) -> str:
    if not state.get("rebalanced"):
        return ""
    month = strategy.months_before(date.fromisoformat(state["rebalanced"]).replace(day=1),
                                   -int(cfg.get("rebalance_months", 1)))
    return month.strftime("%m.%Y")


def check_stops(cfg: dict[str, Any]) -> list[str]:
    """Trailing stop on daily closes in euros. Needs no Scalable session; returns the newly triggered names."""
    if not cfg.get("trailing"):
        return []
    state = store.load_state()
    open_positions = {i: e for i, e in state["managed"].items()
                      if Decimal(e.get("shares", "0")) > 0 and i not in state["stops"]}
    if not open_positions:
        return []
    today = datetime.now().date()
    since = {i: date.fromisoformat(e.get("since") or today.isoformat()) for i, e in open_positions.items()}
    rates = strategy.eur_rates(min(since.values()))
    triggered: dict[str, dict[str, Any]] = {}
    for isin, entry in open_positions.items():
        closes = [c for d, c in strategy.closes_eur(entry["ticker"], since[isin], rates) if d >= since[isin]]
        if not closes:
            store.log("Trailing-Stop", entry["ticker"], "kein Kurs - heute nicht geprüft")
        elif closes[-1] <= max(closes) * (1 - float(cfg["trail_distance"])):
            triggered[isin] = {"date": today.isoformat(), "name": entry["name"],
                               "drop": 1 - closes[-1] / max(closes)}
    with store.locked():
        state = store.load_state()
        state["stops"] |= triggered
        for entry in state["managed"].values():
            entry.setdefault("since", today.isoformat())
        store.save_state(state)
        if triggered and (current := store.load_plan()):
            store.save_plan(current | {"orders": None, "reconciled": None})
    for stop in triggered.values():
        store.log("Trailing-Stop", stop["name"], f"ausgelöst, {stop['drop']:.1%} unter dem Hoch")
    return [stop["name"] for stop in triggered.values()]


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
           capital: float, prices: dict[str, float], cash: float, buying: bool = True, rebalancing: bool = True,
           stops: frozenset[str] = frozenset()) -> tuple[list[dict[str, Any]], list[str]]:
    """Sells first, then buys, plus what could not be bought and why. Only the bot's positions are ever sold.
    Outside a rebalancing date nothing is sold but a triggered stop; `buying` then means the month-end top-up."""
    wanted = {t["isin"]: t for t in targets if t["isin"]}
    sells = _sells(cfg, targets, wanted, positions, capital, rebalancing, stops)
    sold = {s["isin"]: s["eur"] for s in sells}
    buys, notes = _candidates(cfg, wanted, positions, capital, prices, stops | frozenset(sold)) if buying else ([], [])
    fee = float(cfg.get("order_fee_eur", 0))
    if cfg.get("hold_unchanged"):
        counts = _buy_down(cfg, buys, wanted, positions, capital - fee * len(sells), prices,
                           cash + sum(sold.values()) - fee * len(sells), stops | frozenset(sold)) if buying else {}
    else:
        counts = buy_shares(cfg, buys, cash + sum(sold.values()), capital)
    bought = []
    for isin, target in wanted.items():
        count = counts.get(isin, 0)
        if count:
            bought.append({"side": "buy", "isin": isin, "ticker": target["ticker"], "name": target["name"],
                           "shares": str(count), "eur": round(count * prices[isin], 2),
                           "reason": "Restgeld" if isin in positions else "neu in der Auswahl"
                           if cfg.get("hold_unchanged") else "unter Zielgewicht"})
    for item in buys:
        if not counts.get(item["isin"]):
            notes.append(f"{item['ticker']}: 1 Stück kostet {item['price']:.2f} €, offen sind "
                         f"{item['target'] - item['value']:.2f} € - nicht gekauft.")
    return sells + bought, notes


def _sells(cfg: dict[str, Any], targets: list[dict[str, Any]], wanted: dict[str, dict[str, Any]],
           positions: dict[str, dict[str, Any]], capital: float, rebalancing: bool,
           stops: frozenset[str]) -> list[dict[str, Any]]:
    unresolved = {t["ticker"] for t in targets if not t["isin"]}
    step = Decimal(1)  # partial sales in whole shares only
    sells = []
    for isin, pos in positions.items():
        target = wanted.get(isin)
        price = pos["value"] / float(pos["qty"])
        shares, reason = Decimal(0), ""
        if isin in stops:
            shares, reason = pos["qty"], "Trailing-Stop ausgelöst"
        elif not rebalancing:
            continue
        elif target is None and pos["ticker"] not in unresolved:
            shares, reason = pos["qty"], "nicht mehr in der Auswahl"
        elif target and cfg.get("trim") and pos["value"] > float(cfg["trim_trigger"]) * capital:
            keep = Decimal(str(float(cfg["trim_target"]) * capital / price))
            shares = (pos["qty"] - keep.quantize(step, rounding=ROUND_DOWN)).quantize(step, rounding=ROUND_DOWN)
            reason = "Kappung"
        elif target and not cfg.get("hold_unchanged"):
            goal = capital * target["weight"]
            if pos["value"] - goal >= threshold(cfg, goal):
                over = Decimal(str((pos["value"] - goal) / price))
                shares, reason = min(over, pos["qty"]).quantize(step, rounding=ROUND_DOWN), "über Zielgewicht"
        if shares > 0:
            sells.append({"side": "sell", "isin": isin, "ticker": pos["ticker"], "name": pos["name"],
                          "shares": _plain(shares), "eur": float(shares) * price, "reason": reason})
    return sorted(sells, key=lambda s: s["reason"] in ("Kappung", "über Zielgewicht"))  # whole positions first


def _candidates(cfg: dict[str, Any], wanted: dict[str, dict[str, Any]], positions: dict[str, dict[str, Any]],
                capital: float, prices: dict[str, float],
                excluded: frozenset[str]) -> tuple[list[dict[str, Any]], list[str]]:
    buys: list[dict[str, Any]] = []
    notes: list[str] = []
    for isin, target in wanted.items():
        have = positions.get(isin)
        if isin in excluded or (have and cfg.get("hold_unchanged")):
            continue
        goal = capital * target["weight"]
        value = have["value"] if have else 0.0
        limit = threshold(cfg, goal) if have else float(cfg["min_trade_eur"])
        if goal <= value or goal - value < limit:
            continue
        if isin not in prices:
            notes.append(f"{target['ticker']}: kein Kurs in Euro - nicht eingeplant.")
            continue
        buys.append({"isin": isin, "ticker": target["ticker"], "name": target["name"], "price": prices[isin],
                     "target": goal, "value": value})
    return buys, notes


def _buy_down(cfg: dict[str, Any], buys: list[dict[str, Any]], wanted: dict[str, dict[str, Any]],
              positions: dict[str, dict[str, Any]], capital: float, prices: dict[str, float], money: float,
              excluded: frozenset[str]) -> dict[str, int]:
    """The tested rule: new stocks strongest first, each floor(target / price); then the rest of the money one share
    at a time to the stock furthest below its target, never above the cap. One order fee per stock."""
    fee = float(cfg.get("order_fee_eur", 0))
    counts: dict[str, int] = {}
    for item in sorted(buys, key=lambda b: -b["target"]):
        count = max(0, int(min(item["target"], money - fee) // item["price"]))
        if count:
            counts[item["isin"]] = count
            money -= count * item["price"] + fee
    while cfg.get("fill"):
        value = capital - fee * len(counts)
        ceiling = float(cfg.get("fill_max", 1)) * value
        gaps = {}
        for isin, target in wanted.items():
            if isin in excluded or isin not in prices:
                continue
            price, have = prices[isin], positions.get(isin, {}).get("value", 0.0)
            after = have + (counts.get(isin, 0) + 1) * price
            if price + (0 if counts.get(isin) else fee) <= money and after <= ceiling:
                gaps[isin] = value * target["weight"] - (after - price)
        if not gaps:
            break
        isin = max(gaps, key=lambda i: gaps[i])
        money -= prices[isin] + (0 if counts.get(isin) else fee)
        counts[isin] = counts.get(isin, 0) + 1
    return counts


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


def balance(wait: Callable[[float], None] = time.sleep) -> tuple[float, float]:
    """(cash in the account, of it free to buy with) as Scalable names them. A credit line is never used."""
    data = _read(wait, "cash-breakdown")
    cash, free = data.get("cash_balance"), data.get("buying_power_without_credit")
    if cash is None and free is None:  # unknown is not zero
        raise sc.ScError("no_cash", "Scalable nennt kein Guthaben - keine Orderliste.")
    account = float(str(cash if cash is not None else free))
    return max(0.0, account), max(0.0, float(str(free)) if free is not None else account)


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
    state = store.load_state()  # first of all: `sc` answers nothing about a depot before one is chosen
    if not state["portfolio"] and len(state["portfolios"] or load_portfolios(wait)) > 1:
        raise sc.ScError("choose_portfolio", sc.CHOOSE_PORTFOLIO)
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
    ledger.settle(lambda *args: _read(wait, *args))
    note("Depot lesen")
    held = holdings()
    with store.locked():
        state = store.load_state()
        state["isins"] = cache | state["isins"]
        state["stops"] = {i: s for i, s in state["stops"].items()
                          if Decimal(state["managed"].get(i, {}).get("shares", "0")) > 0}
        for isin in [i for i, e in state["managed"].items() if Decimal(e.get("shares", "0")) <= 0]:
            if isin not in ledger.blocked_orders(state):
                del state["managed"][isin]
        store.save_state(state)
    positions = bot_positions(state, held)
    blocked = ledger.blocked_orders(state)
    note("Guthaben abfragen")
    money, spendable = balance(wait)
    capital = sum(p["value"] for p in positions.values()) + money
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
    today = datetime.now().date()
    rebalancing = bool(plan.get("force")) or due(cfg, state, today)
    # shortcut: "month end" is the first week of a month; the daily run computes its plan on the first day.
    topping_up = (not rebalancing and bool(cfg.get("month_end_buy")) and today.day <= 7
                  and money > float(cfg.get("min_cash_share", 0)) * capital)
    plan["orders"], plan["notes"] = orders(
        cfg, open_targets, free, capital, prices, max(0.0, min(money - pending, spendable)),
        (rebalancing or topping_up) and not plan.get("market_down"), rebalancing, frozenset(state["stops"]))
    plan["kind"] = "rebalance" if rebalancing else "topup" if topping_up else "wait"
    if rebalancing:
        for order in plan["orders"]:
            order["rebalance"] = True
        if not plan["orders"]:
            with store.locked():
                store.save_state(store.load_state() | {"rebalanced": today.isoformat()})
    plan["next_rebalance"] = next_rebalance(cfg, store.load_state())
    plan["capital"], plan["cash"] = capital, money
    plan["reconciled"] = datetime.now().isoformat(timespec="minutes")
    return plan


def fresh(plan: dict[str, Any]) -> bool:
    """Orders can be previewed only from a list compared with the depot today."""
    return str(plan.get("reconciled") or "")[:10] == datetime.now().date().isoformat()


def compute(cfg: dict[str, Any], note: Callable[[str], None] = lambda text: None,
            force: bool = False) -> dict[str, Any]:
    """New ranking (about 5 minutes), saved even without a Scalable session, then the depot comparison."""
    ranked = strategy.ranking(cfg, lambda done, total: note(f"Kursdaten {done}/{total}"))
    down = bool(cfg.get("trend_filter")) and not strategy.market_up()
    state = store.load_state()
    held = {e.get("ticker", "") for e in state["managed"].values() if Decimal(e.get("shares", "0")) > 0}
    plan: dict[str, Any] = {"date": datetime.now().isoformat(timespec="minutes"), "market_down": down,
                            "targets": strategy.select(ranked, held, cfg), "orders": None, "notes": [],
                            "model": cfg.get("model_label", ""), "force": force,
                            "reconciled": None}
    store.save_plan(plan)
    plan = reconcile(cfg, plan, note)
    store.save_plan(plan)
    store.log("Plan", "Plan berechnet", f"{len(plan['orders'] or [])} Orders, Kapital {plan['capital']:.2f} €")
    return plan
