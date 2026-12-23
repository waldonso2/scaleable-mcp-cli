"""Preview, confirm, discard. An order is sent at most once; an unclear outcome blocks it until checked."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from . import ledger, sc, store
from . import plan as planning

TTL = 15 * 60
# Errors of `sc` that mean for certain that nothing was submitted; anything else after --confirm is unclear.
NOT_SENT = {
    "confirmation_required", "confirmation_not_found", "confirmation_expired", "confirmation_already_used",
    "confirmation_env_mismatch", "confirmation_fields_mismatch", "confirmation_warning_version_required",
    "confirmation_appropriateness_warning_ack_required", "local_read_only", "no_session",
    "refresh_relogin_required", "trade_input_invalid", "trade_not_tradable", "trade_fractional_sell_unsupported",
    "order_size_below_one_share", "portfolio_select_failed",
    "choose_portfolio", "trade_control_isin_not_allowed", "trade_control_isin_denied",
    "trade_control_order_notional_exceeded", "paused", "not_installed",
}
REFUSED_WORDS = ("forbidden", "not permitted", "not allowed", "access denied", "permission", "403", "read-only")


class OrderError(Exception):
    pass


@dataclass
class Preview:
    session: str
    order: dict[str, Any]
    args: list[str]
    confirmation_id: str
    expires: float
    needs_ack: bool
    shares: str
    data: dict[str, Any]


def arguments(order: dict[str, Any]) -> list[str]:
    return ["broker", "trade", order["side"], "--isin", order["isin"], "--shares", order["shares"],
            "--order-type", "market"]


def find(isin: str, side: str) -> dict[str, Any]:
    plan = store.load_plan() or {}
    # Yesterday's list may hold orders that have been executed since: compare with the depot first.
    if not planning.fresh(plan):
        raise OrderError("Die Orderliste ist nicht von heute - bitte zuerst „Mit Depot abgleichen“.")
    for order in plan.get("orders") or []:
        if order["isin"] == isin and order["side"] == side:
            return dict(order)
    raise OrderError("Diese Order steht nicht (mehr) im Plan.")


def _note_access(error: sc.ScError | None) -> None:
    """The CLI reports no access level, so remember whether order commands were accepted or refused."""
    if error is not None and error.code != "local_read_only" and not any(
            w in str(error).lower() for w in REFUSED_WORDS):
        return
    with store.locked():
        state = store.load_state()
        state["access"] = {"time": datetime.now().isoformat(timespec="minutes"), "ok": error is None,
                           "message": "" if error is None else str(error)}
        store.save_state(state)


def preview(session: str, order: dict[str, Any], previews: dict[str, Preview]) -> str:
    """Phase 1 of `sc broker trade`; returns the key of the stored preview."""
    if order["isin"] in ledger.blocked_orders(store.load_state()):
        raise OrderError("Für diese Aktie wurde schon eine Order gesendet oder ihr Ergebnis ist unklar.")
    args = arguments(order)
    try:
        data = sc.run(*args)
    except sc.ScError as error:
        _note_access(error)
        raise OrderError(str(error)) from error
    _note_access(None)
    confirmation = data.get("confirmation") or {}
    identifier = confirmation.get("id")
    if not identifier:
        raise OrderError("Die Vorschau enthält keine Bestätigungs-ID - nichts zu bestätigen.")
    expires = min(float(confirmation.get("expires_at_epoch") or 0) or time.time() + TTL, time.time() + TTL)
    calculation = (data.get("result") or {}).get("calculation") or {}
    for key in [k for k, p in list(previews.items()) if p.expires < time.time() or p.order["isin"] == order["isin"]]:
        del previews[key]
    previews[str(identifier)] = Preview(
        session, order, args, str(identifier), expires,
        bool(confirmation.get("requires_appropriateness_warning_acknowledgement")),
        str(calculation.get("shares") or order.get("shares") or "0"), data)
    store.log("Vorschau", " ".join(["sc", *args]), f"ID {identifier}")
    return str(identifier)


def confirm(session: str, key: str, acknowledged: bool, previews: dict[str, Preview]) -> str:
    """Phase 2, only with a live preview of this session; the preview is used up whatever happens."""
    found = previews.get(key)
    if found is None or found.session != session:
        raise OrderError("Keine gültige Vorschau - bitte neu anfordern.")
    if time.time() >= found.expires:
        previews.pop(key, None)
        raise OrderError("Die Vorschau ist abgelaufen (15 Minuten) - bitte neu anfordern.")
    if found.needs_ack and not acknowledged:
        raise OrderError("Bitte zuerst die Angemessenheitswarnung bestätigen.")
    if previews.pop(key, None) is None:  # a second click while the first one runs
        raise OrderError("Diese Vorschau wird schon ausgeführt.")
    order, isin = found.order, found.order["isin"]
    args = [*found.args, "--confirm", found.confirmation_id,
            *(["--acknowledge-appropriateness-warning"] if found.needs_ack else [])]
    with store.locked("order"):
        _register(order, found.shares)
        try:
            data = sc.run(*args)
        except sc.ScError as error:
            _note_access(error)
            if error.code in NOT_SENT:
                _unblock(isin)
                raise OrderError(f"Nicht ausgeführt: {error}") from error
            return _finish(found, args, "unclear", str(error))
        except BaseException:
            _finish(found, args, "unclear", "Abbruch während der Ausführung")
            raise
        submission = (data.get("result") or {}).get("order_submission") or {}
        if submission.get("submitted") is not True:
            return _finish(found, args, "unclear", "Antwort ohne Bestätigung der Übermittlung")
        _note_access(None)
        order_id = str(submission.get("order_id") or "")
        return _finish(found, args, "sent", f"Order-ID {order_id}", order_id)


def preview_batch(session: str, selected: list[tuple[str, str]], previews: dict[str, Preview]) -> list[str]:
    """A preview for every ticked (side, ISIN), in the order of the list: sales first. Returns what failed."""
    for key in [k for k, p in list(previews.items()) if p.session == session]:
        del previews[key]  # the page confirming them shows exactly this selection
    problems = []
    for side, isin in selected:
        try:
            preview(session, find(isin, side), previews)
        except OrderError as error:
            problems.append(f"{isin}: {error}")
            if sc.pause_left():
                problems.append("Abfragelimit erreicht - die restlichen Vorschauen später anfordern.")
                break
    return problems


def confirm_batch(session: str, keys: list[str], acknowledged: set[str], previews: dict[str, Preview]
                  ) -> tuple[int, str]:
    """Send the ticked previews one after the other, each once. Stops at the first that is not clearly sent."""
    for key in keys:  # all of them must be fine before the first one is sent
        found = previews.get(key)
        if found is None or found.session != session or time.time() >= found.expires:
            raise OrderError("Eine Vorschau ist ungültig oder abgelaufen - bitte alle neu anfordern.")
        if found.needs_ack and key not in acknowledged:
            raise OrderError(f"{found.order['name']}: bitte zuerst die Angemessenheitswarnung bestätigen.")
    for sent, key in enumerate(keys):
        name = previews[key].order["name"] if key in previews else "Order"
        try:
            status = confirm(session, key, key in acknowledged, previews)
        except OrderError as error:
            return sent, f"{name}: {error}"
        if status == "unclear":
            return sent, f"{name}: Ergebnis UNKLAR - bitte in der Scalable-App prüfen. Nicht erneut ausführen!"
    return len(keys), ""


def _register(order: dict[str, Any], shares: str) -> None:
    """Before sending: note what was there before, and block the stock. A crash leaves it `unclear`."""
    isin = order["isin"]
    try:
        held = planning.holdings().get(isin)
    except sc.ScError as error:
        raise OrderError(f"Nicht ausgeführt, Depot nicht lesbar: {error}") from error
    with store.locked():
        _block(order, shares, held)


def _block(order: dict[str, Any], shares: str, held: dict[str, Any] | None) -> None:
    isin = order["isin"]
    state = store.load_state()
    if isin in ledger.blocked_orders(state):
        raise OrderError("Für diese Aktie wurde schon eine Order gesendet oder ihr Ergebnis ist unklar.")
    # Fix the bot's cash before its first position appears: from then on a missing value would mean none.
    state["cash"] = str(ledger.cash(state, planning.params()))
    if order.get("rebalance"):
        state["rebalanced"] = datetime.now().date().isoformat()
    entry = state["managed"].get(isin)
    if order["side"] == "sell":
        if entry is None or planning.bot_quantity(entry, held) < Decimal(shares):
            raise OrderError("Nicht ausgeführt: so viele Stücke hat der Bot nicht (mehr) im Bestand.")
    elif entry is None:
        state["managed"][isin] = {"ticker": order["ticker"], "name": order["name"], "shares": "0",
                                  "foreign": str(held["qty"] if held else 0)}
    ordered = Decimal(str(order.get("shares") or 0))
    eur = float(order.get("eur") or 0) * float(Decimal(shares) / ordered) if ordered else 0.0
    state["blocked"][isin] = {"status": "unclear", "side": order["side"], "shares": shares, "name": order["name"],
                              "eur": round(eur, 2), "booked": False,
                              "month": datetime.now().strftime("%Y-%m"),
                              "time": datetime.now().isoformat(timespec="minutes")}
    store.save_state(state)


def _unblock(isin: str) -> None:
    with store.locked():
        state = store.load_state()
        state["blocked"].pop(isin, None)
        store.save_state(state)


def _finish(found: Preview, args: list[str], status: str, detail: str, order_id: str = "") -> str:
    isin = found.order["isin"]
    with store.locked():
        state = store.load_state()
        state["blocked"][isin].update(status=status, order_id=order_id)  # booked only once it is executed
        state["last_execution"] = {"time": datetime.now().isoformat(timespec="minutes"), "status": status,
                                   "side": found.order["side"], "name": found.order["name"]}
        store.save_state(state)
    store.log("Order unklar" if status == "unclear" else "Order gesendet", " ".join(["sc", *args]), detail)
    return status


def acknowledge(isin: str, executed: bool | None) -> None:
    """The user looked into the Scalable app: unblock, and book an open order if it went through."""
    cfg = planning.params()
    with store.locked():
        state = store.load_state()
        entry = state["blocked"].get(isin)
        if entry is None:
            return
        if ledger.is_open(entry):
            if executed is None:
                raise OrderError("Bitte angeben, ob die Order in der Scalable-App ausgeführt wurde.")
            if executed:
                shares = Decimal(entry["shares"])
                ledger.book(state, cfg, isin, entry["side"], shares, ledger.estimate(entry, shares))
        del state["blocked"][isin]
        store.save_state(state)
    store.log("Order freigegeben", isin, {True: "war ausgeführt", False: "war nicht ausgeführt", None: "-"}[executed])


def discard(session: str, key: str, previews: dict[str, Preview]) -> None:
    found = previews.get(key)
    if found is not None and found.session == session:
        del previews[key]
        store.log("Vorschau verworfen", " ".join(["sc", *found.args]), found.confirmation_id)
