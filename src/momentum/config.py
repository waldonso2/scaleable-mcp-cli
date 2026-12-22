"""config.json (parameters and the app password's hash) and the data directory."""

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
    "notify_url": "",
    "public_url": "",
    "read_only": False,
    "bind": "0.0.0.0",  # noqa: S104 - reachable in the home network; allowed_networks filters the clients
    "port": 8000,
    "allowed_networks": ["127.0.0.0/8", "::1/128", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                         "100.64.0.0/10", "fc00::/7", "fe80::/10"],
    "secure_cookie": False,
    "password_hash": "",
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


def set_password(password: str) -> None:
    """Write the hash into config.json, keeping every other setting (the file keeps its owner and mode)."""
    path = config_path()
    own = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    own["password_hash"] = hash_password(password)
    path.write_text(json.dumps(own, indent=2) + "\n", encoding="utf-8")
