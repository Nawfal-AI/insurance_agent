"""PII detection/redaction used for logs, traces and persisted text (GDPR / revDSG data minimisation)."""
from __future__ import annotations

import re

_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("ahv", re.compile(r"\b756[.\s]?\d{4}[.\s]?\d{4}[.\s]?\d{2}\b")),          # Swiss AVS/AHV number
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,4})?\b")),
    ("email", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("phone", re.compile(r"(?<!\w)(?:\+|00)\d{1,3}[\s().-]?\d(?:[\s().-]?\d){7,11}\b")),
    ("card", re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b")),
]


def detect_pii(text: str) -> list[str]:
    return sorted({kind for kind, rx in _PATTERNS if rx.search(text or "")})


def redact(text: str) -> str:
    out = text or ""
    for kind, rx in _PATTERNS:
        out = rx.sub(f"[REDACTED:{kind}]", out)
    return out
