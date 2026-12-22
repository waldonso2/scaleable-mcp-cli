"""`momentum serve | plan | set-password | notify-test | discover`."""

from __future__ import annotations

import argparse
import getpass
import json
import sys

from . import config, notify, plan, sc, store, strategy


def monthly_plan() -> int:
    cfg = config.load()
    try:
        with store.locked("plan"):
            result = plan.compute(cfg)
    except sc.ScError as error:
        # The ranking is saved; the usual case on the 1st is an expired session.
        text = ("Neuer Monatsplan: bitte bei Scalable anmelden und „Mit Depot abgleichen“."
                if error.code in sc.RELOGIN else f"Monatsplan ohne Depotabgleich: {error}")
        store.log("Plan", "Monatsplan", text)
        notify.send(cfg, text)
        return 0 if error.code in sc.RELOGIN else 1
    except (strategy.MarketError, OSError, ValueError) as error:
        store.log("Plan", "Monatsplan", f"fehlgeschlagen: {error}")
        notify.send(cfg, f"Monatsplan fehlgeschlagen: {error}")
        return 1
    orders = result["orders"] or []
    sells = sum(o["side"] == "sell" for o in orders)
    notify.send(cfg, f"Neuer Monatsplan: {sells} Verkäufe, {len(orders) - sells} Käufe. Bitte prüfen.")
    return 0


def discover() -> int:
    """Read-only: print what `sc` really answers, to check the field names before the first order."""
    for args in (["whoami"], ["broker", "holdings"], ["broker", "search", "CrowdStrike"]):
        print("$ sc", " ".join(args))
        try:
            print(json.dumps(sc.run(*args), indent=2, ensure_ascii=False)[:3000])
        except sc.ScError as error:
            print(f"Fehler {error.code}: {error}")
            return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="momentum")
    parser.add_argument("command", choices=["serve", "plan", "set-password", "notify-test", "discover"])
    command = parser.parse_args(argv).command
    if command == "plan":
        return monthly_plan()
    if command == "discover":
        return discover()
    if command == "notify-test":
        return 0 if notify.send(config.load(), "Testnachricht") else 1
    if command == "set-password":
        password = getpass.getpass("App-Passwort: ") if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
        if len(password) < 8:
            print("Das Passwort braucht mindestens 8 Zeichen.", file=sys.stderr)
            return 1
        config.set_password(password)
        print("Passwort gespeichert (Dienst neu starten, um Sitzungen zu beenden).")
        return 0
    import uvicorn

    from .web import create_app

    cfg = config.load()
    # proxy_headers off: the client address decides about access and must not come from a header.
    uvicorn.run(create_app(), host=cfg["bind"], port=int(cfg["port"]), proxy_headers=False, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
