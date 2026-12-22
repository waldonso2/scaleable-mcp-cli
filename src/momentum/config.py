"""config.json (parameters) and the data directory."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "start_capital_eur": 5000,
    "top_n": 20,
    "lookback_days": 182,
    "max_weight": 0.13,
    "min_trade_eur": 25,
    "sell_rank": 30,  # a stock the bot holds stays until it drops below this rank
    "band": 0.25,  # no trim or top-up while a position is within this share of its target
    "skip_days": 0,  # leave the most recent days out of the momentum (e.g. 30 with lookback 365: "12-1")
    "trend_filter": False,  # no buys while the S&P 500 is below its 200-day average
    "fractional_sells": False,  # trim in fractions of a share (buys are whole shares only, `sc` cannot do more)
    "order_fee_eur": 0.99,  # per order, only used by the backtest
    "notify_url": "",
    "public_url": "",
    "read_only": False,
    "bind": "0.0.0.0",  # noqa: S104 - reachable in the home network; allowed_networks filters the clients
    "port": 8443,
    "redirect_port": 8000,  # plain HTTP, only forwards to HTTPS; 0 = off
    "tls": True,  # false only behind a reverse proxy that does HTTPS
    "allowed_hosts": [],  # further names the app answers to (IP addresses always)
    "allowed_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                         "100.64.0.0/10", "fc00::/7", "fe80::/10"],
    "secure_cookie": False,
}


def config_path() -> Path:
    return Path(os.environ.get("MOMENTUM_CONFIG", "config.json"))


def data_dir() -> Path:
    path = Path(os.environ.get("MOMENTUM_DATA", "data"))
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def load() -> dict[str, Any]:
    path = config_path()
    own = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return DEFAULTS | own


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"scrypt${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$")
        return hmac.compare_digest(hash_password(password, base64.b64decode(salt)), stored)
    except ValueError:
        return False
