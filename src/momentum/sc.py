"""The official Scalable CLI (`sc`) as a subprocess: JSON envelope, rate limit pause, device-code login."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import config, crypto, sandbox, store

TIMEOUT = 120.0
LOGIN_PROMPT_TIMEOUT = 30.0
MIN_PAUSE = 90  # seconds without any call after RATE_LIMITED
RELOGIN = {"no_session", "refresh_relogin_required"}
CHOOSE_PORTFOLIO = "Es gibt mehrere Depots: bitte unter „Einstellungen“ eines wählen, dann neu abgleichen."
MAX_SESSION_FILE = 1024 * 1024
# Paths `sc` may use besides the system, its own directory and its temporary home (tests add their fake here).
SANDBOX_READ: list[str] = []
SANDBOX_WRITE: list[str] = []


class ScError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def binary() -> str:
    return os.environ.get("MOMENTUM_SC", "sc")


def environment(home: Path) -> dict[str, str]:
    """Only what `sc` needs: no credential paths and no setting of the app."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ") or k.startswith("FAKE_SC")}
    return keep | {"HOME": str(home), "XDG_CONFIG_HOME": str(home), "TMPDIR": str(home), "NO_COLOR": "1"}


def command_line(home: Path, args: list[str]) -> list[str]:
    program = shutil.which(binary()) or binary()
    if not os.access(program, os.X_OK):
        raise FileNotFoundError(program)
    return sandbox.command(program, args, read=[str(Path(program).resolve().parent), *SANDBOX_READ],
                           write=[str(home), *SANDBOX_WRITE])


def _unpack(home: Path) -> None:
    """The stored session files into the temporary home of `sc`, which keeps its session in files."""
    stored = config.data_dir() / "session.enc"
    if stored.exists():
        files = json.loads(crypto.unseal(crypto.data_key(), stored.read_bytes(), "session"))
        for name, content in files.items():
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            path.write_bytes(base64.b64decode(content))
            path.chmod(0o600)
    cfg = home / "scalable-cli" / "config.toml"
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        cfg.write_text('[auth]\nsession_backend = "file"\nsigning_key_backend = "file"\n', encoding="utf-8")


def _pack(home: Path) -> None:
    files = {str(p.relative_to(home)): base64.b64encode(p.read_bytes()).decode() for p in home.rglob("*")
             if p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_SESSION_FILE}
    blob = crypto.seal(crypto.data_key(), json.dumps(files).encode(), "session")
    crypto.write_atomic(config.data_dir() / "session.enc", blob)


def _home() -> Path:
    return Path(tempfile.mkdtemp(prefix="momentum-sc-"))  # in the service's private /tmp


def _keep(home: Path) -> None:
    """Save the session after a call. A failure here must never replace the call's result: an order that was just
    sent would look as if it had not been."""
    try:
        _pack(home)
    except (OSError, crypto.Locked, crypto.KeyMissing) as error:
        store.log("sc", "Sitzung speichern", f"fehlgeschlagen - bitte neu anmelden: {error}")


@contextmanager
def session_home() -> Iterator[Path]:
    """One `sc` call at a time: decrypt, run, encrypt again (tokens rotate), remove the readable copy."""
    with store.locked("sc"):
        home = _home()
        try:
            _unpack(home)
            try:
                yield home
            finally:
                _keep(home)
        finally:
            shutil.rmtree(home, ignore_errors=True)


def pause_left() -> int:
    path = config.data_dir() / "rate_limit_until"
    until = float(path.read_text()) if path.exists() else 0.0
    return max(0, int(until - time.time() + 0.999))


def _pause(message: str) -> None:
    found = re.search(r"retry after (\d+)", message, re.I)
    seconds = max(MIN_PAUSE, int(found.group(1)) if found else 0)
    (config.data_dir() / "rate_limit_until").write_text(str(time.time() + seconds))


def _execute(home: Path, args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command_line(home, [*args, "--json"]), capture_output=True, text=True,
                          env=environment(home), timeout=TIMEOUT, cwd=home)


def _select_portfolio(home: Path, args: tuple[str, ...]) -> None:
    """With more than one depot, `sc` needs a saved choice (orders accept no other way) and forgets it at every
    login. So before each broker command the depot chosen in the app is saved again, if `sc` has another one."""
    if args[0] != "broker" or args[1] in ("portfolios", "context"):
        return
    chosen = store.load_state().get("portfolio")
    if not chosen:
        return
    try:
        context = json.loads((home / "scalable-cli" / "broker_context.json").read_text(encoding="utf-8"))
        if context.get("portfolio_id") == chosen:
            return
    except (OSError, ValueError):
        pass
    done = _execute(home, ("broker", "context", "select", "--portfolio-id", chosen))
    try:
        ok = json.loads(done.stdout)["ok"]
    except (ValueError, KeyError, TypeError):
        ok = False
    if ok is not True:
        store.log("sc", "Depot wählen", (done.stderr or done.stdout).strip()[:300])
        raise ScError("portfolio_select_failed", "Das gewählte Depot ließ sich nicht setzen - bitte neu wählen.")


def run(*args: str) -> dict[str, Any]:
    """`sc <args> --json` once, never repeated. `ok` decides: errors can come with exit code 0."""
    if left := pause_left():
        raise ScError("paused", f"Scalable hat das Abfragelimit gemeldet - bitte noch {left} s warten.")
    command = " ".join(["sc", *args])
    try:
        with session_home() as home:
            _select_portfolio(home, args)
            done = _execute(home, args)
    except crypto.Locked as error:
        raise ScError("locked", str(error)) from None
    except subprocess.TimeoutExpired:
        store.log("sc", command, "Timeout")
        raise ScError("timeout", "Keine Antwort der Scalable CLI (Timeout).") from None
    except (FileNotFoundError, PermissionError) as error:  # before anything ran; other errors stay "unclear"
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
        if "multiple portfolios" in message:
            with store.locked():
                store.save_state(store.load_state() | {"portfolio": None, "portfolios": []})
            code, message = "choose_portfolio", CHOOSE_PORTFOLIO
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
        self.stored = threading.Event()  # the new session is saved (or the login failed)

    def start(self, read_only: bool) -> None:
        crypto.data_key()  # locked: fail before anything starts
        with self.mutex:
            self._stop()
            self.lines = []
            self.stored.clear()
            args = ["login", *(["--local-read-only"] if read_only else [])]
            home = _home()
            try:
                _unpack(home)
                process = subprocess.Popen(command_line(home, args), stdout=subprocess.PIPE,
                                           stderr=subprocess.STDOUT, text=True, env=environment(home), cwd=home)
            except BaseException:
                shutil.rmtree(home, ignore_errors=True)
                raise
            self.process = process
        store.log("Anmeldung", " ".join(["sc", *args]), "gestartet")
        seen, stored = threading.Event(), self.stored

        def read() -> None:
            try:
                for line in process.stdout or []:
                    self.lines.append(line.rstrip("\n"))
                    if self.prompt():
                        seen.set()
                if process.wait() == 0:
                    with store.locked("sc"):
                        _keep(home)
            finally:
                shutil.rmtree(home, ignore_errors=True)
                stored.set()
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
        if code is None or not self.stored.is_set():
            return "waiting"
        return "done" if code == 0 else "failed"

    def error(self) -> str:
        rest = [line for line in self.lines if line.strip()]
        return rest[-1][:300] if rest else "unbekannter Fehler"

    def _stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.kill()
            self.process.wait()
