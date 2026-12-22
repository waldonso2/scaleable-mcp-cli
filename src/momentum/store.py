"""state.json, plan.json and the protocol. Web app and monthly timer share them, so writes take a file lock."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from . import config


@contextmanager
def locked(name: str = "state") -> Iterator[None]:
    with open(config.data_dir() / f"{name}.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _read(name: str) -> Any:
    path = config.data_dir() / name
    # A damaged file raises: starting over with an empty state would forget which positions are the bot's.
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _write(name: str, value: Any) -> None:
    path = config.data_dir() / name
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        json.dump(value, handle, indent=2, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def load_state() -> dict[str, Any]:
    # managed: positions the bot bought; blocked: orders sent or unclear; isins: ticker -> ISIN
    return {"managed": {}, "isins": {}, "blocked": {}, "access": None, "last_execution": None} | (
        _read("state.json") or {})


def save_state(state: dict[str, Any]) -> None:
    _write("state.json", state)


def load_plan() -> dict[str, Any] | None:
    plan: dict[str, Any] | None = _read("plan.json")
    return plan


def save_plan(plan: dict[str, Any]) -> None:
    _write("plan.json", plan)


def log(action: str, command: str, result: str) -> None:
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "action": action, "command": command,
             "result": result[:2000]}
    with open(config.data_dir() / "protocol.jsonl", "a", encoding="utf-8",
              opener=lambda p, f: os.open(p, f, 0o600)) as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def protocol(limit: int = 200) -> list[dict[str, str]]:
    path = config.data_dir() / "protocol.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    return [json.loads(line) for line in reversed(lines)]
