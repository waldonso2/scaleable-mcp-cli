"""What the bot owns: its shares and its cash, booked from what really happened to an order."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from . import sc, store

EXECUTED = {"FILLED", "SETTLED"}
ENDED = {"CANCELLED", "CANCELED", "REJECTED", "EXPIRED", "FAILED"}  # anything else counts as still open


def cash(state: dict[str, Any], cfg: dict[str, Any]) -> Decimal:
    """The bot's own money: capital paid in, minus buys, plus sales. A new bot starts with the start capital."""
    if state.get("cash") is not None:
        return Decimal(str(state["cash"]))
    return Decimal(0) if state["managed"] else Decimal(str(cfg["start_capital_eur"]))


def is_open(entry: dict[str, Any]) -> bool:
    """Not booked yet: unclear, or sent and not known to be executed."""
    return entry["status"] == "unclear" or not entry.get("booked", True)


def blocked_orders(state: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Orders that must not be sent again: open ones until resolved, executed ones until the month ends.
    One exception: what was bought this month may still be sold when its trailing stop triggers."""
    month = datetime.now().strftime("%Y-%m")
    stops = state.get("stops") or {}
    return {isin: b for isin, b in state["blocked"].items()
            if is_open(b) or (b["month"] == month and not (b["side"] == "buy" and isin in stops))}


def book(state: dict[str, Any], cfg: dict[str, Any], isin: str, side: str, shares: Decimal, eur: Decimal) -> None:
    before = cash(state, cfg)
    entry = state["managed"].get(isin)
    sign = 1 if side == "buy" else -1
    if entry is not None:
        if side == "buy" and Decimal(entry["shares"]) <= 0:
            entry["since"] = datetime.now().date().isoformat()  # the trailing stop's high counts from here
        entry["shares"] = str(max(Decimal(0), Decimal(entry["shares"]) + sign * shares))
    state["cash"] = str((before - sign * eur).quantize(Decimal("0.01")))


def add_capital(cfg: dict[str, Any], amount: Decimal) -> Decimal:
    """Pay money into the bot (negative: take it out); the next order list follows."""
    with store.locked():
        state = store.load_state()
        state["cash"] = str((cash(state, cfg) + amount).quantize(Decimal("0.01")))
        store.save_state(state)
    store.log("Kapital", f"{amount:+.2f} €", f"Guthaben des Bots: {state['cash']} €")
    return Decimal(state["cash"])


def estimate(entry: dict[str, Any], shares: Decimal) -> Decimal:
    """The preview's price for `shares`, where the broker names no amount."""
    ordered = Decimal(str(entry["shares"]))
    return Decimal(str(entry.get("eur", 0))) * shares / ordered if ordered else Decimal(0)


def settle(cfg: dict[str, Any], read: Callable[..., dict[str, Any]]) -> None:
    """Ask what became of the sent orders and book the executed shares. `read` runs `sc broker`."""
    for isin, entry in store.load_state()["blocked"].items():
        if entry["status"] != "sent" or not is_open(entry) or not entry.get("order_id"):
            continue
        try:
            answer = read("transaction", "details", "--transaction-id", entry["order_id"])
        except sc.ScError as error:
            if error.code in sc.RELOGIN or error.code in ("rate_limited", "paused", "locked"):
                raise
            continue  # e.g. not listed yet: stays open
        trade = answer.get("security_trade") or {}
        status = str(trade.get("status") or "").upper()
        if status not in EXECUTED | ENDED:
            continue
        filled = (trade.get("number_of_shares") or {}).get("filled")
        shares = Decimal(str(filled if filled is not None else entry["shares"] if status in EXECUTED else 0))
        total = trade.get("total_amount")
        eur = abs(Decimal(str(total))) if total is not None else estimate(entry, shares)
        with store.locked():
            state = store.load_state()
            current = state["blocked"].get(isin)
            if current is None or not is_open(current):
                continue
            if shares > 0:
                book(state, cfg, isin, current["side"], shares, eur)
                current.update(status="filled", booked=True)
            else:
                del state["blocked"][isin]  # nothing happened: the stock is free again
            store.save_state(state)
        result = f"{shares} Stück, {eur:.2f} €" if shares > 0 else f"nicht ausgeführt ({status})"
        store.log("Ausführung", f"{entry['side']} {entry['name']}", result)
