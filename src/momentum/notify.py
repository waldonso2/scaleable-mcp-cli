"""Push message to ntfy or a Home Assistant webhook."""

from __future__ import annotations

import json
import urllib.request
from typing import Any

from . import store


def send(cfg: dict[str, Any], text: str) -> bool:
    url, link = str(cfg.get("notify_url") or ""), str(cfg.get("public_url") or "")
    if not url:
        return False
    if not url.startswith(("http://", "https://")):
        store.log("Benachrichtigung", "notify_url", "keine http(s)-Adresse")
        return False
    headers = {"Title": "Momentum-Bot"}
    if "/api/webhook/" in url:  # Home Assistant: trigger.json.message / .url
        body = json.dumps({"title": "Momentum-Bot", "message": text, "url": link}).encode()
        headers["Content-Type"] = "application/json"
    else:  # ntfy
        body = f"{text}\n{link}".encode()
        if link:
            headers["Click"] = link
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=headers), timeout=15):  # noqa: S310
            pass
    except (OSError, ValueError) as error:
        store.log("Benachrichtigung", "notify_url", f"fehlgeschlagen: {type(error).__name__}")
        return False
    store.log("Benachrichtigung", "notify_url", "gesendet")
    return True
