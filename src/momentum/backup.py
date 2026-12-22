"""`momentum backup` / `restore`: state, plan and protocol in one file, encrypted with a passphrase of its own
(scrypt + AES-256-GCM) - so it opens in a new container too. The Scalable session is not included: log in again."""

from __future__ import annotations

import json
import secrets

from . import config, crypto, store

MAGIC = b"MOMBAK1\n"


def create(passphrase: str) -> bytes:
    if len(passphrase) < crypto.MIN_PASSPHRASE:
        raise ValueError(f"Die Passphrase braucht mindestens {crypto.MIN_PASSPHRASE} Zeichen.")
    with store.locked("plan"), store.locked():
        content = {"state": store.load_state(), "plan": store.load_plan(), "settings": store.load_settings(),
                   "protocol": list(reversed(store.protocol(10_000)))}
    salt = secrets.token_bytes(16)
    return MAGIC + salt + crypto.seal(crypto.stretch(passphrase, salt), json.dumps(content).encode(), "backup")


def restore(blob: bytes, passphrase: str) -> None:
    """Checked completely before anything is replaced."""
    if not blob.startswith(MAGIC):
        raise ValueError("Das ist keine Sicherung des Momentum-Bots.")
    salt, sealed = blob[len(MAGIC):len(MAGIC) + 16], blob[len(MAGIC) + 16:]
    try:
        content = json.loads(crypto.unseal(crypto.stretch(passphrase, salt), sealed, "backup"))
    except crypto.KeyMissing:
        raise ValueError("Falsche Passphrase oder beschädigte Sicherung.") from None
    state, plan, protocol = content["state"], content["plan"], content["protocol"]
    with store.locked("plan"), store.locked():
        crypto.data_key()
        (config.data_dir() / "protocol.enc").unlink(missing_ok=True)
        store.save_state(state)
        store.save_settings(content.get("settings") or {})
        if plan is not None:
            store.save_plan(plan)
        for entry in protocol:
            store.log(entry["action"], entry["command"], entry["result"])
