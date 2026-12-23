#!/usr/bin/env python3
"""A stand-in for Scalable's `sc` CLI: same JSON envelope (checked against scalable-cli's source), no account.

Controlled through files in FAKE_SC_DIR: `mode` (space-separated words: no_session, rate_limit, forbidden,
exit0_error, timeout_submit, unclear, expired, no_submit_flag, ack, confirmed_login), `holdings.json`, `calls`.
Also usable to try the UI by hand: MOMENTUM_SC=tests/fake_sc.py FAKE_SC_DIR=/tmp/fake momentum serve
"""

import json
import math
import os
import sys
import time
from pathlib import Path

ctl = Path(os.environ["FAKE_SC_DIR"])
cfg = Path(os.environ["XDG_CONFIG_HOME"]) / "scalable-cli"
args = sys.argv[1:]
with open(ctl / "calls", "a") as log:
    log.write(" ".join(args) + "\n")
mode = (ctl / "mode").read_text().split() if (ctl / "mode").exists() else []
PRICE = 100.0


def option(name):
    return args[args.index(name) + 1] if name in args else None


def answer(data):
    print(json.dumps({"ok": True, "command": " ".join(args[:3]), "data": data}))
    sys.exit(0)


def fail(code, message, exit_code=10):
    print(json.dumps({"ok": False, "command": " ".join(args[:3]), "error": {"code": code, "message": message}}))
    sys.exit(0 if "exit0_error" in mode else exit_code)


def wrapped(result, **extra):
    answer({"account_id": "acc-1", "portfolio_id": "pf-1", "result": result, **extra})


if args[0] == "login":
    print("Open this URL:\nhttps://secure.scalable.example/device?user_code=ABCD-EFGH\n")
    print("Verify the code ABCD-EFGH in your browser.\n", flush=True)
    for _ in range(600):
        if (ctl / "confirmed").exists():
            (cfg / "session").write_text("read-only" if "--local-read-only" in args else "full")
            sys.exit(0)
        time.sleep(0.05)
    print("Error: Device code login expired before completion")
    sys.exit(20)

assert args[-1] == "--json", args
if "no_session" in mode:
    fail("no_session", "No active session. Run 'sc login'.", 20)
if "rate_limit" in mode:
    fail("rate_limited", "RATE_LIMITED: too many requests, retry after 5 seconds", 30)
if args[0] == "whoami":
    session = cfg / "session"
    answer({"session": {"local_read_only": session.exists() and session.read_text() == "read-only"}})

holdings_file = ctl / "holdings.json"
held = json.loads(holdings_file.read_text()) if holdings_file.exists() else []
def price(isin):
    path = ctl / "prices.json"
    return json.loads(path.read_text()).get(isin) if path.exists() else PRICE


if args[:2] == ["broker", "portfolios"] or args[:3] == ["broker", "context", "select"]:
    depots = (ctl / "portfolios").read_text().split() if (ctl / "portfolios").exists() else ["pf-1"]
    saved = cfg / "scalable-cli" / "broker_context.json"
    if args[1] == "context":
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(json.dumps({"account_id": "acc-1", "portfolio_id": option("--portfolio-id")}))
        answer({})
    wrapped({"portfolios": [{"portfolio_id": p} for p in depots]})
if args[0] == "broker" and (ctl / "portfolios").exists() and "--portfolio-id" not in args:
    saved = cfg / "scalable-cli" / "broker_context.json"
    if not saved.exists():
        fail("error", "Unable to resolve broker portfolio id: multiple portfolios found [pf-1, pf-2].")
if args[:2] == ["broker", "cash-breakdown"]:
    money = ctl / "cash.json"
    wrapped(json.loads(money.read_text()) if money.exists()
            else {"cash_balance": "5000", "buying_power_without_credit": "5000"})
if args[0] == "quotes":
    items = []
    for isin in option("--isin").split(","):
        value = price(isin)
        items.append({"isin": isin, "status": "ok" if value else "quote_unavailable",
                      "quote": {"ask_price": str(value), "currency": "EUR"} if value else None})
    answer({"items": items})
command = args[1]
orders_file = ctl / "orders.json"
placed = json.loads(orders_file.read_text()) if orders_file.exists() else {}
if command == "transaction":
    order = placed.get(option("--transaction-id"))
    if order is None:
        fail("not_found", "transaction not found")
    words = [w for w in mode if w.startswith("status=")]
    status = words[0].split("=")[1] if words else "FILLED"
    filled = 0 if status in ("CANCELLED", "REQUESTED") else float(order["shares"])
    wrapped({"id": option("--transaction-id"), "security_trade": {
        "status": status, "number_of_shares": {"filled": filled, "total": order["shares"]},
        "total_amount": filled * order["price"]}})
if command == "transactions":
    wrapped({"items": []})
if command == "holdings":
    wrapped({"count": len(held), "items": held, "crypto_items": []})
if command == "search":
    catalogue = json.loads((ctl / "search.json").read_text())
    wrapped({"items": catalogue.get(args[2], [])})

assert command == "trade", args
side, isin = args[2], option("--isin")
if "forbidden" in mode:
    fail("backend_http_error", "GraphQL HTTP error 403: trading is not permitted for this client", 30)
size = {"amount": option("--amount"), "shares": option("--shares")}
shares = size["shares"] or str(math.floor(float(size["amount"]) / price(isin)))
if shares == "0":
    fail("order_size_below_one_share", "ORDER_SIZE_BELOW_ONE_SHARE: amount is below one share")
state_file = cfg / "confirmations.json"
confirmations = json.loads(state_file.read_text()) if state_file.exists() else {}
intent = [side, isin, size["amount"], size["shares"]]
confirm = option("--confirm")
if confirm is None:
    identifier = f"scb1_{len(confirmations):026x}"
    confirmations[identifier] = {"intent": intent, "used": False}
    state_file.write_text(json.dumps(confirmations))
    fields = [{"path": "/result/intent/isin", "label": "ISIN", "value": isin},
              {"path": "/result/costs/entry_total", "label": "Entry costs", "value": "0.99"},
              {"path": "/result/warnings/appropriateness", "label": "Warning", "value": None}]
    wrapped(
        {"intent": {"side": side, "isin": isin, **size}, "calculation": {"shares": shares},
         "order_submission": {"submitted": False, "reason": "phase_1_preview_only"}},
        confirmation={"id": identifier, "expires_at_epoch": int(time.time()) + 900,
                      "requires_appropriateness_warning_acknowledgement": "ack" in mode},
        presentation={"section_order": ["costs"], "sections": {"costs": {"title": "Order and costs",
                                                                         "fields": fields}}},
    )

entry = confirmations.get(confirm)
if entry is None:
    fail("confirmation_not_found", "CONFIRMATION_NOT_FOUND: no phase 1 snapshot")
if entry["used"]:
    fail("confirmation_already_used", "CONFIRMATION_ALREADY_USED: already consumed")
if "expired" in mode:
    fail("confirmation_expired", "CONFIRMATION_EXPIRED: confirmation id expired")
assert entry["intent"] == intent, "phase 2 must repeat the phase 1 arguments"
if "timeout_submit" in mode:
    time.sleep(30)
if "unclear" in mode:
    fail("order_submission_failed", "ORDER_SUBMISSION_FAILED: connection lost", 30)
entry["used"] = True
state_file.write_text(json.dumps(confirmations))
position = next((h for h in held if h["isin"] == isin), None)
if position is None:
    position = {"isin": isin, "name": isin, "quantity": 0, "valuation": 0, "pending_quantity": 0}
    held.append(position)
position["quantity"] += float(shares) if side == "buy" else -float(shares)
position["valuation"] = position["quantity"] * price(isin)
holdings_file.write_text(json.dumps([h for h in held if h["quantity"] > 0]))
order_id = f"order-{len(placed) + 1}"
placed[order_id] = {"shares": shares, "price": price(isin)}
orders_file.write_text(json.dumps(placed))
submitted = {} if "no_submit_flag" in mode else {"submitted": True, "order_id": order_id}
wrapped({"intent": {"side": side, "isin": isin}, "order_submission": submitted},
        confirmation={"id": confirm, "consumed": True})
