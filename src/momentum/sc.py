"""The official Scalable CLI (`sc`) as a subprocess: JSON envelope, rate limit pause, device-code login."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from typing import Any

from . import config, store

TIMEOUT = 120.0
LOGIN_PROMPT_TIMEOUT = 30.0
MIN_PAUSE = 90  # seconds without any call after RATE_LIMITED
RELOGIN = {"no_session", "refresh_relogin_required"}


class ScError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def binary() -> str:
    return os.environ.get("MOMENTUM_SC", "sc")


def environment() -> dict[str, str]:
    """`sc` keeps its session below the data directory, in files (there is no keyring in a container)."""
    home = config.data_dir() / "sc"
    cfg = home / "scalable-cli" / "config.toml"
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        cfg.write_text('[auth]\nsession_backend = "file"\nsigning_key_backend = "file"\n', encoding="utf-8")
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ") or k.startswith("FAKE_SC")}
    return keep | {"HOME": str(home), "XDG_CONFIG_HOME": str(home), "NO_COLOR": "1"}


def pause_left() -> int:
    path = config.data_dir() / "rate_limit_until"
    until = float(path.read_text()) if path.exists() else 0.0
    return max(0, int(until - time.time() + 0.999))


def _pause(message: str) -> None:
    found = re.search(r"retry after (\d+)", message, re.I)
    seconds = max(MIN_PAUSE, int(found.group(1)) if found else 0)
    (config.data_dir() / "rate_limit_until").write_text(str(time.time() + seconds))


def run(*args: str) -> dict[str, Any]:
    """`sc <args> --json` once, never repeated. `ok` decides: errors can come with exit code 0."""
    if left := pause_left():
        raise ScError("paused", f"Scalable hat das Abfragelimit gemeldet - bitte noch {left} s warten.")
    command = " ".join(["sc", *args])
    try:
        done = subprocess.run([binary(), *args, "--json"], capture_output=True, text=True, env=environment(),
                              timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        store.log("sc", command, "Timeout")
        raise ScError("timeout", "Keine Antwort der Scalable CLI (Timeout).") from None
    except OSError as error:
        store.log("sc", command, f"nicht ausführbar: {error}")
        raise ScError("not_installed", "Die Scalable CLI (sc) ist nicht installiert.") from None
    try:
        body = json.loads(done.stdout)
        ok = body["ok"]
    except (ValueError, KeyError, TypeError):
        text = (done.stderr or done.stdout).strip()[:300] or f"Exit-Code {done.returncode}"
        store.log("sc", command, text)
        raise ScError("unreadable", f"Unverständliche Antwort der Scalable CLI: {text}") from None
    if ok is not True:
        error_body = body.get("error") or {}
        code, message = str(error_body.get("code") or "error"), str(error_body.get("message") or "Fehler")
        store.log("sc", command, f"Fehler {code}: {message}")
        if code == "rate_limited" or "RATE_LIMITED" in message:
            _pause(message)
            code = "rate_limited"
        raise ScError(code, message)
    if args[0] != "whoami":  # every look at the status page asks it
        store.log("sc", command, "ok")
    data: dict[str, Any] = body.get("data") or {}
    return data


def broker(*args: str) -> dict[str, Any]:
    """Read commands of `sc broker` wrap their answer in data.result."""
    data = run("broker", *args)
    result = data.get("result", data)
    return result if isinstance(result, dict) else {}


def session() -> dict[str, Any]:
    try:
        data = run("whoami")
    except ScError as error:
        state = "expired" if error.code in RELOGIN else "error"
        return {"state": state, "message": str(error), "local_read_only": False}
    return {"state": "ok", "message": "", "local_read_only": bool((data.get("session") or {}).get("local_read_only"))}


class Login:
    """`sc login` (OAuth device code): the human confirms in the browser, this process never sees credentials."""

    def __init__(self) -> None:
        self.process: subprocess.Popen[str] | None = None
        self.lines: list[str] = []
        self.mutex = threading.Lock()

    def start(self, read_only: bool) -> None:
        with self.mutex:
            self._stop()
            self.lines = []
            args = [binary(), "login", *(["--local-read-only"] if read_only else [])]
            process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       env=environment())
            self.process = process
        store.log("Anmeldung", " ".join(["sc", *args[1:]]), "gestartet")
        seen = threading.Event()

        def read() -> None:
            for line in process.stdout or []:
                self.lines.append(line.rstrip("\n"))
                if self.prompt():
                    seen.set()
            seen.set()

        threading.Thread(target=read, daemon=True).start()
        seen.wait(LOGIN_PROMPT_TIMEOUT)

    def prompt(self) -> tuple[str, str] | None:
        text = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(self.lines))
        url = re.search(r"Open this URL:\s*(https://\S+)", text)
        code = re.search(r"Verify the code\s+(\S+)", text)
        return (url.group(1), code.group(1)) if url and code else None

    def status(self) -> str:
        """none, waiting, done or failed."""
        if self.process is None:
            return "none"
        code = self.process.poll()
        if code is None:
            return "waiting"
        return "done" if code == 0 else "failed"

    def error(self) -> str:
        rest = [line for line in self.lines if line.strip()]
        return rest[-1][:300] if rest else "unbekannter Fehler"

    def _stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
