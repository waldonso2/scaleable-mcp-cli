"""Encryption of everything the app stores: AES-256-GCM (256-bit symmetric keys also hold against quantum computers).

Host key (32 random bytes, never in the data directory in production) from, in this order:
``$CREDENTIALS_DIRECTORY/momentum-key`` (systemd), ``$MOMENTUM_KEY_FD`` (the `momentum` wrapper),
``$MOMENTUM_KEY_FILE``, else ``data/secret.key`` (development and tests).

Two tiers. *Host*: the app password's hash and the protocol, so login works and events are written while locked.
*Data*: Scalable session, state and plan, encrypted with a random data key; ``keyring.json`` holds that key wrapped
by the host key - plus the master passphrase (scrypt) when one is set. Changing the passphrase rewrites only that
one file, atomically. The passphrase never touches the disk; unlocking keeps its scrypt result in
``$MOMENTUM_RUNTIME/unlock.key`` (RAM, gone after a restart).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import tempfile
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import config

MAGIC = b"MOM1"
KEY_NAME = "momentum-key"
MIN_PASSPHRASE = 12
_memory: dict[str, bytes] = {}  # unlock cache without a runtime directory (development, tests)
_from_fd: list[bytes] = []


class KeyMissing(Exception):
    """The host key is missing or doesn't fit the data."""


class Locked(Exception):
    """A master passphrase is set and was not entered since the start."""


def write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")  # mode 0600
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _material() -> bytes:
    credentials = os.environ.get("CREDENTIALS_DIRECTORY")
    if credentials and (Path(credentials) / KEY_NAME).is_file():
        found = (Path(credentials) / KEY_NAME).read_bytes()
    elif os.environ.get("MOMENTUM_KEY_FD"):
        if not _from_fd:
            with os.fdopen(int(os.environ["MOMENTUM_KEY_FD"]), "rb") as f:
                _from_fd.append(f.read())
        found = _from_fd[0]
    elif os.environ.get("MOMENTUM_KEY_FILE"):
        found = Path(os.environ["MOMENTUM_KEY_FILE"]).read_bytes()
    else:
        local = config.data_dir() / "secret.key"
        if not local.exists():
            if (config.data_dir() / "keyring.json").exists() or (config.data_dir() / "auth.enc").exists():
                raise KeyMissing("Der Schlüssel fehlt: Befehle im Container mit `momentum` ausführen.")
            write_atomic(local, base64.urlsafe_b64encode(secrets.token_bytes(32)))
        found = local.read_bytes()
    found = found.strip()
    if len(found) < 32:
        raise KeyMissing("Der Schlüssel ist zu kurz oder leer.")
    return found


def _derive(material: bytes, info: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info.encode()).derive(material)


def host_key() -> bytes:
    return _derive(_material(), "momentum host v1")


def seal(key: bytes, data: bytes, purpose: str) -> bytes:
    """`purpose` is authenticated, so one file can't be swapped for another."""
    nonce = secrets.token_bytes(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, purpose.encode())


def unseal(key: bytes, blob: bytes, purpose: str) -> bytes:
    if blob[:4] != MAGIC:
        raise KeyMissing(f"Unbekanntes Dateiformat ({purpose}).")
    try:
        return AESGCM(key).decrypt(blob[4:16], blob[16:], purpose.encode())
    except InvalidTag:
        raise KeyMissing(f"Die Daten ({purpose}) passen nicht zum Schlüssel oder sind beschädigt.") from None


def stretch(passphrase: str, salt: bytes) -> bytes:
    return hashlib.scrypt(passphrase.encode(), salt=salt, n=2**16, r=8, p=1, maxmem=128 * 1024 * 1024, dklen=32)


def _keyring() -> dict[str, str | None]:
    path = config.data_dir() / "keyring.json"
    if not path.exists():
        _write_keyring(secrets.token_bytes(32), None, None)
    ring: dict[str, str | None] = json.loads(path.read_text(encoding="utf-8"))
    return ring


def _wrapping_key(stretched: bytes | None) -> bytes:
    return _derive(_material() + (stretched or b""), "momentum wrap v1")


def _write_keyring(key: bytes, salt: bytes | None, stretched: bytes | None) -> None:
    ring = {"salt": base64.b64encode(salt).decode() if salt else None,
            "wrapped": base64.b64encode(seal(_wrapping_key(stretched), key, "data-key")).decode()}
    write_atomic(config.data_dir() / "keyring.json", json.dumps(ring).encode())


def _cache() -> Path | None:
    runtime = os.environ.get("MOMENTUM_RUNTIME")
    return Path(runtime) / "unlock.key" if runtime else None


def _cached() -> bytes | None:
    path = _cache()
    if path is None:
        return _memory.get(str(config.data_dir()))
    return path.read_bytes() if path.exists() else None


def _remember(stretched: bytes | None) -> None:
    path = _cache()
    if path is None:
        if stretched is None:
            _memory.pop(str(config.data_dir()), None)
        else:
            _memory[str(config.data_dir())] = stretched
    elif stretched is None:
        path.unlink(missing_ok=True)
    else:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_atomic(path, stretched)


def passphrase_set() -> bool:
    return _keyring()["salt"] is not None


def locked() -> bool:
    return passphrase_set() and _cached() is None


def data_key() -> bytes:
    ring = _keyring()
    stretched = _cached() if ring["salt"] else None
    if ring["salt"] and stretched is None:
        raise Locked("Gesperrt: bitte unter „Sicherheit“ die Passphrase eingeben.")
    try:
        return unseal(_wrapping_key(stretched), base64.b64decode(ring["wrapped"] or ""), "data-key")
    except KeyMissing:
        if ring["salt"]:  # the passphrase was changed elsewhere: ask again
            _remember(None)
            raise Locked("Gesperrt: bitte unter „Sicherheit“ die Passphrase eingeben.") from None
        raise


def unlock(passphrase: str) -> bool:
    ring = _keyring()
    if not ring["salt"]:
        return True
    stretched = stretch(passphrase, base64.b64decode(ring["salt"]))
    try:
        unseal(_wrapping_key(stretched), base64.b64decode(ring["wrapped"] or ""), "data-key")
    except KeyMissing:
        return False
    _remember(stretched)
    return True


def lock() -> None:
    _remember(None)


def set_passphrase(new: str | None) -> None:
    """Set, change or (None) remove the master passphrase; the data must be unlocked."""
    key = data_key()
    if new is None:
        _write_keyring(key, None, None)
        _remember(None)
        return
    if len(new) < MIN_PASSPHRASE:
        raise ValueError(f"Die Passphrase braucht mindestens {MIN_PASSPHRASE} Zeichen.")
    salt = secrets.token_bytes(16)
    stretched = stretch(new, salt)
    _write_keyring(key, salt, stretched)
    _remember(stretched)
