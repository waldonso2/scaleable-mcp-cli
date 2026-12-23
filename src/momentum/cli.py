"""`momentum serve | plan | set-password | notify-test | discover | backup | restore | migrate | renew-cert`."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from . import backup, config, crypto, guard, notify, plan, sc, store, strategy, tls


def daily_run() -> int:
    """The timer, every morning: check the trailing stops, and on a new month compute the plan."""
    cfg = config.load()
    if crypto.locked():
        notify.send(cfg, "Die Daten sind gesperrt. Bitte die Passphrase eingeben und den Plan berechnen.")
        return 0
    params = plan.params()
    try:
        with store.locked("plan"):
            if hit := plan.check_stops(params):
                notify.send(cfg, f"Trailing-Stop ausgelöst: {', '.join(hit)}. Bitte abgleichen und Verkauf freigeben.")
            if str((store.load_plan() or {}).get("date") or "")[:7] == datetime.now().strftime("%Y-%m"):
                return 0
            result = plan.compute(params)
    except sc.ScError as error:
        # The ranking is saved; the usual case on the 1st is an expired session.
        text = ("Neuer Monatsplan: bitte bei Scalable anmelden und „Mit Depot abgleichen“."
                if error.code in sc.RELOGIN else f"Monatsplan ohne Depotabgleich: {error}")
        store.log("Plan", "Monatsplan", text)
        notify.send(cfg, text)
        return 0 if error.code in sc.RELOGIN else 1
    except (strategy.MarketError, OSError, ValueError) as error:
        store.log("Plan", "Täglicher Lauf", f"fehlgeschlagen: {error}")
        notify.send(cfg, f"Täglicher Lauf fehlgeschlagen: {error}")
        return 1
    orders = result["orders"] or []
    sells = sum(o["side"] == "sell" for o in orders)
    trend = " Trendfilter: keine Käufe." if result["market_down"] else ""
    notify.send(cfg, f"Neuer Monatsplan: {sells} Verkäufe, {len(orders) - sells} Käufe.{trend} Bitte prüfen.")
    return 0


def discover() -> int:
    """Read-only: print what `sc` really answers, to check the field names before the first order."""
    for args in (["whoami"], ["broker", "holdings"], ["broker", "search", "CrowdStrike"],
                 ["quotes", "--isin", "US22788C1053"], ["broker", "transactions", "--page-size", "3"]):
        print("$ sc", " ".join(args))
        try:
            print(json.dumps(sc.run(*args), indent=2, ensure_ascii=False)[:3000])
        except sc.ScError as error:
            print(f"Fehler {error.code}: {error}")
            return 1
    return 0


def addresses() -> list[str]:
    """This machine's addresses (`hostname -I`), for the certificate."""
    try:
        return subprocess.run(["hostname", "-I"], capture_output=True, text=True, timeout=10, check=True).stdout.split()
    except (OSError, subprocess.SubprocessError):
        return []


def renew_cert(directory: Path) -> str:
    extra_names, extra_ips = tls.extra_names(directory)
    name = socket.gethostname().lower()
    return tls.ensure_certificate(directory, [name, *extra_names], [*addresses(), *extra_ips])


def redirect_app(cfg: dict[str, Any]) -> Any:
    """Plain HTTP only answers with the HTTPS address - and only for names the app knows."""

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        raw = dict(scope["headers"]).get(b"host", b"").decode("latin-1")
        status, headers = 400, []
        if guard.known_host(raw, cfg):
            host = guard.host_of(raw)
            host = f"[{host}]" if ":" in host else host
            status, headers = 308, [(b"location", f"https://{host}:{cfg['port']}/".encode("latin-1"))]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    return app


def serve() -> int:
    import uvicorn

    from .web import create_app

    cfg = config.load()
    # proxy_headers off: the client address decides about access and must not come from a header.
    options: dict[str, Any] = {"host": cfg["bind"], "proxy_headers": False, "access_log": False,
                               "server_header": False}
    if not cfg["tls"]:
        uvicorn.run(create_app(), port=int(cfg["port"]), **options)
        return 0
    certificate, key = os.environ.get("MOMENTUM_TLS_CERT"), os.environ.get("MOMENTUM_TLS_KEY")
    if not (certificate and key):
        directory = config.data_dir() / "tls"
        print(renew_cert(directory))
        certificate, key = str(directory / "cert.pem"), str(directory / "key.pem")
    if cfg["redirect_port"]:
        plain = uvicorn.Server(uvicorn.Config(redirect_app(cfg), port=int(cfg["redirect_port"]), lifespan="off",
                                              **options))
        threading.Thread(target=plain.run, daemon=True).start()
    server = uvicorn.Config(create_app(), port=int(cfg["port"]), ssl_certfile=certificate, ssl_keyfile=key, **options)
    server.load()
    if server.ssl is None:
        raise RuntimeError("TLS ist eingeschaltet, aber kein TLS-Kontext entstanden.")
    # TLS 1.3 only: its key exchange is the post-quantum hybrid X25519MLKEM768 with OpenSSL 3.5 (Debian 13).
    server.ssl.minimum_version = ssl.TLSVersion.TLSv1_3
    uvicorn.Server(server).run()
    return 0


def secret(prompt: str) -> str:
    if not (sys.stdin.isatty() or prompt.startswith("Sicherung")):
        return sys.stdin.readline().rstrip("\n")
    try:
        return getpass.getpass(prompt)  # from the terminal, also while stdin is the backup file
    except EOFError:
        raise ValueError("Für die Passphrase ist ein Terminal nötig (im Container: pct enter).") from None


def data_command(command: str) -> int:
    """backup writes to stdout, restore reads stdin; the passphrases are asked on the terminal."""
    try:
        if crypto.locked() and not crypto.unlock(secret("Sicherung: Master-Passphrase der Daten: ")):
            print("Die Master-Passphrase stimmt nicht.", file=sys.stderr)
            return 1
        if command == "backup":
            sys.stdout.buffer.write(backup.create(secret("Sicherung: neue Passphrase der Datei: ")))
        else:
            backup.restore(sys.stdin.buffer.read(), secret("Sicherung: Passphrase der Datei: "))
            print("Wiederhergestellt. Bitte neu bei Scalable anmelden.", file=sys.stderr)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="momentum")
    parser.add_argument("command", choices=["serve", "plan", "set-password", "notify-test", "discover", "backup",
                                            "restore", "migrate", "renew-cert"])
    parser.add_argument("--dir", default="/etc/momentum/tls", help="renew-cert: where CA and certificate are kept")
    args = parser.parse_args(argv)
    command = args.command
    if command == "plan":
        return daily_run()
    if command == "discover":
        return discover()
    if command == "notify-test":
        return 0 if notify.send(config.load(), "Testnachricht") else 1
    if command == "set-password":
        password = secret("App-Passwort: ")
        if len(password) < 8:
            print("Das Passwort braucht mindestens 8 Zeichen.", file=sys.stderr)
            return 1
        store.set_password(password)
        print("Passwort gespeichert. Alle offenen Sitzungen sind beendet.")
        return 0
    if command in ("backup", "restore"):
        return data_command(command)
    if command == "migrate":
        store.migrate()
        return 0
    if command == "renew-cert":
        print(renew_cert(Path(args.dir)))
        return 0
    return serve()


if __name__ == "__main__":
    sys.exit(main())
