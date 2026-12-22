"""Masks what must not be kept in the protocol or shown in messages."""

from __future__ import annotations

import re

_RULES = [
    (re.compile(r"\bscb1_[A-Za-z0-9]+"), "scb1_…"),  # confirmation id
    (re.compile(r"\beyJ[\w-]+\.[\w-]+\.[\w-]+"), "…token…"),  # JWT
    (re.compile(r"(?i)\b(bearer|token|secret|password|code)([=: ]+)[A-Za-z0-9._~+/-]{12,}"), r"\1\2…"),
    (re.compile(r"\b(https?://\S*?/api/webhook/)\S+"), r"\1…"),
    (re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b"), "…IBAN…"),
    (re.compile(r"(?<![\w.,-])\d{8,}(?![\w.,])"), "…"),  # account and depot numbers
]


def redact(text: str) -> str:
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text
