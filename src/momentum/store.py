"""State, plan, protocol and the app password, encrypted (crypto.py). Web app and monthly timer share them."""

from __future__ import annotations

import base64
import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from . import config, crypto
from .redact import redact


@contextmanager
def locked(name: str = "state") -> Iterator[None]:
    with open(config.data_dir() / f"{name}.lock", "a", opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(name: str) -> Any:
    path = config.data_dir() / f"{name}.enc"
    # A damaged file raises: starting over with an empty state would forget which positions are the bot's.
    if not path.exists():
        return None
    return json.loads(crypto.unseal(crypto.data_key(), path.read_bytes(), name))


def _write(name: str, value: Any) -> None:
    blob = crypto.seal(crypto.data_key(), json.dumps(value, ensure_ascii=False).encode(), name)
    crypto.write_atomic(config.data_dir() / f"{name}.enc", blob)


def load_state() -> dict[str, Any]:
    # managed: positions the bot bought; blocked: orders sent or unclear; isins: ticker -> ISIN
    # stops: ISIN -> triggered trailing stop; rebalanced: day of the last rebalancing
    empty: dict[str, Any] = {"managed": {}, "isins": {}, "blocked": {}, "stops": {}, "rebalanced": None,
                             "portfolio": None, "portfolios": [], "access": None, "last_execution": None}
    return empty | (_read("state") or {})


def save_state(state: dict[str, Any]) -> None:
    _write("state", state)


def load_settings() -> dict[str, Any]:
    """What was changed on the page Einstellungen (config.json belongs to root)."""
    return _read("settings") or {}


def save_settings(value: dict[str, Any]) -> None:
    _write("settings", value)


def load_models() -> dict[str, Any]:
    """{active: key, own: {key: model}} (profiles.py)."""
    return _read("models") or {}


def save_models(value: dict[str, Any]) -> None:
    _write("models", value)


def load_backtest() -> dict[str, Any] | None:
    found: dict[str, Any] | None = _read("backtest")
    return found


def save_backtest(value: dict[str, Any]) -> None:
    _write("backtest", value)


def load_plan() -> dict[str, Any] | None:
    plan: dict[str, Any] | None = _read("plan")
    return plan


def save_plan(plan: dict[str, Any]) -> None:
    _write("plan", plan)


def log(action: str, command: str, result: str) -> None:
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "action": redact(action),
             "command": redact(command), "result": redact(result)[:2000]}
    line = base64.b64encode(crypto.seal(crypto.host_key(), json.dumps(entry, ensure_ascii=False).encode(),
                                        "protocol"))
    with open(config.data_dir() / "protocol.enc", "ab", opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        handle.write(line + b"\n")


def protocol(limit: int = 200) -> list[dict[str, str]]:
    path = config.data_dir() / "protocol.enc"
    if not path.exists():
        return []
    lines = path.read_bytes().splitlines()[-limit:]
    key = crypto.host_key()
    return [json.loads(crypto.unseal(key, base64.b64decode(line), "protocol")) for line in reversed(lines)]


def auth() -> dict[str, Any]:
    """The app password's hash and the session generation (host tier: needed to log in while locked)."""
    path = config.data_dir() / "auth.enc"
    if not path.exists():
        return {"password_hash": "", "generation": 0}
    found: dict[str, Any] = json.loads(crypto.unseal(crypto.host_key(), path.read_bytes(), "auth"))
    return found


def save_auth(value: dict[str, Any]) -> None:
    crypto.write_atomic(config.data_dir() / "auth.enc",
                        crypto.seal(crypto.host_key(), json.dumps(value).encode(), "auth"))


def set_password(password: str) -> None:
    """A new password ends every open session (generation)."""
    with locked("auth"):
        save_auth({"password_hash": config.hash_password(password), "generation": auth()["generation"] + 1})


def migrate() -> None:
    """Encrypt what version 0.1.0 stored readable; safe to run again."""
    data = config.data_dir()
    for name in ("state", "plan"):
        old = data / f"{name}.json"
        if old.exists():
            _write(name, json.loads(old.read_text(encoding="utf-8")))
            old.unlink()
    old = data / "protocol.jsonl"
    if old.exists():
        for line in old.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            log(entry["action"], entry["command"], entry["result"])
        old.unlink()
    if (config.load().get("password_hash")) and not auth()["password_hash"]:
        save_auth({"password_hash": config.load()["password_hash"], "generation": 1})
