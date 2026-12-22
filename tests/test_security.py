"""Encryption at rest, passphrase, sandbox, host names, login brake, sessions, backup, migration."""

import base64
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from momentum import backup, cli, config, crypto, guard, redact, sandbox, sc, store
from momentum import web as webapp

from .conftest import ISINS, PASSWORD, Browser, etf

PASSPHRASE = "a long master passphrase"
AAA = ISINS["AAA"]


def data_files() -> list[Path]:
    return [p for p in config.data_dir().rglob("*") if p.is_file() and p.name != "secret.key"]


def login_scalable(web: Browser, world) -> None:
    web.post("/scalable")
    (world.dir / "confirmed").touch()
    assert web.app.state.login.stored.wait(20)


def test_nothing_readable_is_stored(web, world):
    login_scalable(web, world)
    web.make_plan()
    key = web.post("/order/vorschau", isin=AAA, side="buy").headers["location"].rsplit("/", 1)[1]
    web.post("/order/bestaetigen", key=key)
    stored = b"".join(p.read_bytes() for p in data_files())
    for secret in (AAA.encode(), b"Alpha", b"full", b"scrypt$", PASSWORD.encode(), b"Order gesendet", b"scb1_"):
        assert secret not in stored, secret
    assert store.load_state()["managed"][AAA]["ticker"] == "AAA"
    assert any(e["action"] == "Order gesendet" for e in store.protocol())


def test_the_session_survives_between_calls_and_leaves_no_copy(web, world, monkeypatch, tmp_path):
    homes = []
    real = sc._home
    monkeypatch.setattr(sc, "_home", lambda: homes.append(real()) or homes[-1])
    login_scalable(web, world)
    assert (config.data_dir() / "session.enc").exists()
    assert sc.session() == {"state": "ok", "message": "", "local_read_only": False}
    assert homes and not any(h.exists() for h in homes)


@pytest.mark.skipif(not sandbox.supported(), reason="kernel without Landlock")
def test_sandboxed_program_cannot_read_the_data(world, tmp_path):
    secret = config.data_dir() / "secret.key"
    crypto.host_key()
    home = tmp_path / "home"
    home.mkdir()
    code = f"open({str(secret)!r}).read()"
    line = sandbox.command(sys.executable, ["-c", code], read=[sys.prefix, sys.base_prefix], write=[str(home)])
    done = subprocess.run(line, capture_output=True, text=True, timeout=30)
    assert done.returncode != 0 and "PermissionError" in done.stderr
    line = sandbox.command(sys.executable, ["-c", f"open({str(home / 'x')!r}, 'w')"],
                           read=[sys.prefix, sys.base_prefix], write=[str(home)])
    assert subprocess.run(line, timeout=30).returncode == 0


def test_passphrase_locks_the_data_and_the_wrong_one_does_not_open_it(web, world, monkeypatch):
    web.make_plan()
    assert web.post("/sicherheit/passphrase", new="short", again="short").headers["location"] == "/sicherheit"
    assert not crypto.passphrase_set()
    web.post("/sicherheit/passphrase", new=PASSPHRASE, again="different one!")
    assert not crypto.passphrase_set()
    web.post("/sicherheit/passphrase", new=PASSPHRASE, again=PASSPHRASE)
    assert crypto.passphrase_set() and not crypto.locked()
    web.post("/sicherheit/sperren")
    assert crypto.locked()
    assert web.client.get("/plan", follow_redirects=False).headers["location"] == "/sicherheit"
    assert "Die Daten sind gesperrt" in web.get("/sicherheit").text
    assert web.get("/protokoll").status_code == 200  # events are still written and shown
    assert sc.session()["state"] == "error"
    web.post("/sicherheit/entsperren", passphrase="not the passphrase")
    assert crypto.locked()
    web.post("/sicherheit/entsperren", passphrase=PASSPHRASE)
    assert not crypto.locked() and "AAA" in web.get("/plan").text
    web.post("/sicherheit/passphrase", remove="ja")
    assert not crypto.passphrase_set() and "AAA" in web.get("/plan").text


def test_monthly_plan_only_reminds_while_locked(world, monkeypatch):
    crypto.set_passphrase(PASSPHRASE)
    crypto.lock()
    sent = []
    monkeypatch.setattr(cli.notify, "send", lambda cfg, text: sent.append(text))
    assert cli.main(["plan"]) == 0
    assert "gesperrt" in sent[0] and not world.calls()


def test_wrong_key_is_refused(world, monkeypatch, tmp_path):
    store.save_state(store.load_state())
    other = tmp_path / "other.key"
    other.write_bytes(base64.b64encode(os.urandom(32)))
    monkeypatch.setenv("MOMENTUM_KEY_FILE", str(other))
    with pytest.raises(crypto.KeyMissing):
        store.load_state()
    with pytest.raises(crypto.KeyMissing):
        store.auth()
    other.write_bytes(b"short")
    with pytest.raises(crypto.KeyMissing):
        crypto.host_key()


def test_key_handed_over_by_file_descriptor(world, monkeypatch):
    read, write = os.pipe()
    os.write(write, b"k" * 44)
    os.close(write)
    monkeypatch.setenv("MOMENTUM_KEY_FD", str(read))
    monkeypatch.setattr(crypto, "_from_fd", [])
    assert crypto.host_key() == crypto.host_key()  # read once, kept


def test_only_known_names_and_no_cross_site_posts(web):
    assert web.client.get("/anmelden-app", headers={"host": "evil.example"}).status_code == 400
    for name in ("192.168.1.9:8443", "[fd00::1]:8443", "localhost"):
        assert web.client.get("/anmelden-app", headers={"host": name}).status_code == 200, name
    assert web.client.post("/plan/neu", data={"csrf": web.csrf},
                           headers={"sec-fetch-site": "cross-site"}).status_code == 403
    cfg = {"public_url": "https://bot.example:8443", "allowed_hosts": ["momentum"]}
    assert guard.known_host("bot.example", cfg) and guard.known_host("momentum.fritz.box:8443", cfg)
    assert not guard.known_host("momentum.evil.example", cfg) and not guard.known_host("", cfg)


def test_brake_per_client_and_for_all():
    brake = guard.Throttle(limit=2, window=60, global_limit=3)

    def wrong(client: str) -> bool:
        with brake.attempt(client) as a:
            return bool(a)

    assert wrong("10.0.0.1") and wrong("10.0.0.1") and not wrong("10.0.0.1")
    assert wrong("10.0.0.2")  # another client is not locked out ...
    assert not wrong("10.0.0.3")  # ... until all together reach the limit
    assert guard.Throttle.key("2001:db8::1") == guard.Throttle.key("2001:db8::ffff")
    brake = guard.Throttle(limit=1)
    with brake.attempt("a") as a:
        a[0] = True
    assert wrong_once(brake, "a")


def wrong_once(brake: guard.Throttle, client: str) -> bool:
    with brake.attempt(client) as a:
        return bool(a)


def test_sessions_end_when_idle_or_the_password_changes(web, monkeypatch):
    session = next(iter(web.app.state.sessions.values()))
    session.seen = time.time() - webapp.IDLE_SECONDS - 1
    assert web.client.get("/", follow_redirects=False).headers["location"] == "/anmelden-app"
    other = Browser()
    store.set_password("another password 1")
    assert other.client.get("/", follow_redirects=False).headers["location"] == "/anmelden-app"


def test_old_logins_repeat_the_password(web, world):
    session = next(iter(web.app.state.sessions.values()))
    session.checked = time.time() - webapp.REAUTH_SECONDS - 1
    assert "App-Passwort zur Bestätigung" in web.get("/scalable").text
    web.post("/scalable", password="wrong")
    web.post("/sicherheit/passphrase", new=PASSPHRASE, again=PASSPHRASE)
    assert not [c for c in world.calls() if "login" in c] and not crypto.passphrase_set()
    web.post("/sicherheit/passphrase", new=PASSPHRASE, again=PASSPHRASE, password=PASSWORD)
    assert crypto.passphrase_set()


def test_security_page_and_health(web):
    page = web.get("/sicherheit").text
    assert "AES-256-GCM" in page and "ohne HTTPS in der App" in page
    assert web.get("/ca.crt").status_code == 404
    assert web.client.get("/healthz").json() == {"ok": True}


def test_protocol_is_redacted(world):
    store.log("sc", "sc broker trade --confirm scb1_abc123", "Bearer abcdefghijklmnop DE89 3704 0044 0532 0130 00 "
              "https://ha.lan/api/webhook/geheim123456")
    entry = store.protocol()[0]
    text = entry["command"] + entry["result"]
    for secret in ("scb1_abc123", "abcdefghijklmnop", "3704", "geheim123456"):
        assert secret not in text
    assert redact.redact(f"ISIN {AAA}, 5000 Euro am 2026-12-21T08:00") == f"ISIN {AAA}, 5000 Euro am 2026-12-21T08:00"


def test_backup_restores_into_a_new_container(world, tmp_path, monkeypatch):
    with store.locked():
        state = store.load_state()
        state["managed"][AAA] = {"ticker": "AAA", "name": "Alpha", "shares": "3", "foreign": "0"}
        store.save_state(state)
    store.log("x", "y", "z")
    blob = backup.create(PASSPHRASE)
    assert AAA.encode() not in blob
    monkeypatch.setenv("MOMENTUM_DATA", str(tmp_path / "new"))  # another container, another key
    with pytest.raises(ValueError, match="Falsche Passphrase"):
        backup.restore(blob, "wrong passphrase!")
    with pytest.raises(ValueError, match="keine Sicherung"):
        backup.restore(b"something", PASSPHRASE)
    backup.restore(blob, PASSPHRASE)
    assert store.load_state()["managed"][AAA]["shares"] == "3"
    assert [e["command"] for e in store.protocol()] == ["y"]


def test_backup_and_restore_commands(world, monkeypatch, capsysbinary):
    monkeypatch.setattr(cli, "secret", lambda prompt: PASSPHRASE)
    assert cli.main(["backup"]) == 0
    blob = capsysbinary.readouterr().out
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(blob)))
    assert cli.main(["restore"]) == 0
    monkeypatch.setattr(cli, "secret", lambda prompt: "too short")
    assert cli.main(["backup"]) == 1
    crypto.set_passphrase(PASSPHRASE)
    crypto.lock()
    assert cli.main(["backup"]) == 1


def test_data_of_version_0_1_0_is_encrypted_once(world):
    data = config.data_dir()
    old = {"managed": {AAA: {"shares": "2"}}, "isins": {}, "blocked": {}}
    (data / "state.json").write_text(json.dumps(old))
    (data / "plan.json").write_text(json.dumps({"date": "2026-12-01T08:00"}))
    (data / "protocol.jsonl").write_text(json.dumps({"time": "t", "action": "a", "command": "c", "result": "r"}) + "\n")
    path = config.config_path()
    path.write_text(json.dumps(json.loads(path.read_text()) | {"password_hash": config.hash_password("from 0.1.0")}))
    (data / "auth.enc").unlink()
    assert cli.main(["migrate"]) == 0
    assert cli.main(["migrate"]) == 0
    assert not list(data.glob("*.json*")) or [p.name for p in data.glob("*.json")] == ["keyring.json"]
    assert store.load_state()["managed"][AAA]["shares"] == "2" and store.load_plan()["date"].startswith("2026")
    assert config.check_password("from 0.1.0", store.auth()["password_hash"])
    assert [e["action"] for e in store.protocol()] == ["a"]
    assert AAA.encode() not in b"".join(p.read_bytes() for p in data_files())
    assert etf()["isin"]


class Libc:
    """Stands in for the kernel: the real restriction happens in the sandboxed child, which coverage can't see."""

    def __init__(self, abi: int, fail: int = -1):
        self.abi, self.fail, self.calls = abi, fail, []

    def syscall(self, number, *args):
        self.calls.append(number)
        if number == self.fail:
            return -1
        return self.abi if number == sandbox._CREATE and args[0] is None else 0

    def prctl(self, *args):
        return 0


def test_sandbox_rules_for_every_abi_and_its_failures(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(os, "execv", lambda program, args: ran.append(args))
    monkeypatch.setattr(os, "close", lambda fd: None)
    file = tmp_path / "f"
    file.write_text("x")
    for abi in (1, 2, 3, 5):
        monkeypatch.setattr(sandbox, "_libc", lambda abi=abi: Libc(abi))
        assert sandbox.restrict([str(file), "/does/not/exist"], [str(tmp_path)])
    monkeypatch.setattr(sandbox, "_libc", lambda: Libc(0))
    assert not sandbox.restrict([], [])
    for number in (sandbox._ADD_RULE, sandbox._RESTRICT):
        monkeypatch.setattr(sandbox, "_libc", lambda number=number: Libc(3, fail=number))
        with pytest.raises(OSError):
            sandbox.restrict([str(tmp_path)], [])
        sandbox.main(["--ro", str(tmp_path), "--rw", str(tmp_path), "--", "/bin/true", "a"])
    assert ran == [["/bin/true", "a"]] * 2
    with pytest.raises(SystemExit):
        sandbox.main(["--nope", "x", "--", "y"])


def test_a_session_that_cannot_be_saved_does_not_turn_a_sent_order_into_not_sent(web, world, monkeypatch):
    web.make_plan()
    key = web.post("/order/vorschau", isin=AAA, side="buy").headers["location"].rsplit("/", 1)[1]

    def full_disk(home):
        raise OSError("No space left on device")

    monkeypatch.setattr(sc, "_pack", full_disk)
    web.post("/order/bestaetigen", key=key)
    assert store.load_state()["blocked"][AAA]["status"] == "sent"
    assert any("Sitzung" in e["command"] for e in store.protocol())
