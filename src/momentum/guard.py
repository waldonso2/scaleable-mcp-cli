"""In front of the web app: which names it answers to, and the brake on wrong passwords."""

from __future__ import annotations

import ipaddress
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit

LOCAL_SUFFIXES = ("local", "lan", "home.arpa", "fritz.box", "internal", "localdomain")


def host_of(raw: str) -> str:
    """The host of a Host header, without port and brackets, lower case."""
    raw = raw.strip().lower()
    if raw.startswith("["):
        return raw[1:raw.index("]")] if "]" in raw else raw
    return raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw


def known_host(raw: str, cfg: dict[str, Any]) -> bool:
    """IP addresses always (DNS rebinding needs a name the attacker controls), names only when known."""
    host = host_of(raw)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    names = {"localhost", socket.gethostname().lower(), *(str(h).lower() for h in cfg.get("allowed_hosts") or [])}
    if public := urlsplit(str(cfg.get("public_url") or "")).hostname:
        names.add(public.lower())
    first, _, rest = host.partition(".")
    return host in names or (first in names and rest in LOCAL_SUFFIXES)


class Throttle:
    """Per client (IPv6 by /64): after `limit` wrong passwords within `window` seconds no attempt for `window`; all
    clients together after `global_limit`. An attempt counts before the check and is taken back when it was right,
    and only `slots` checks run at once (scrypt takes memory)."""

    def __init__(self, limit: int = 5, window: int = 900, global_limit: int = 30, slots: int = 2):
        self.limit, self.window, self.global_limit = limit, window, global_limit
        self._fails: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(slots)

    @staticmethod
    def key(client: str) -> str:
        try:
            ip = ipaddress.ip_address(client)
        except ValueError:
            return client
        return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)

    @contextmanager
    def attempt(self, client: str) -> Iterator[list[bool]]:
        """Yields an empty list when refused, else [False]: set it to True when the password was right."""
        key, now = self.key(client), time.monotonic()
        with self._lock:
            self._fails = {k: kept for k, v in self._fails.items() if (kept := [t for t in v if now - t < self.window])}
            refused = (len(self._fails.get(key, [])) >= self.limit
                       or sum(map(len, self._fails.values())) >= self.global_limit
                       or not self._slots.acquire(blocking=False))
            if not refused:
                self._fails.setdefault(key, []).append(now)
        if refused:
            yield []
            return
        right = [False]
        try:
            yield right
        finally:
            self._slots.release()
            if right[0]:
                with self._lock:
                    self._fails.pop(key, None)
