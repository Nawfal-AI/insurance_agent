"""API-key authentication, role-based permissions and per-user rate limiting.

Keys are never stored: the server holds only SHA-256 digests (see scripts/create_api_key.py).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "caseworker": frozenset({"ask", "feedback", "runs:read:own"}),
    "supervisor": frozenset({"ask", "feedback", "runs:read:own", "runs:read:all",
                             "approvals:read", "approvals:decide", "traces:read"}),
    "admin": frozenset({"ask", "feedback", "runs:read:own", "runs:read:all", "approvals:read",
                        "traces:read", "monitoring:read", "metrics:read"}),
}


class AuthError(Exception):
    pass


@dataclass(frozen=True)
class Principal:
    user: str
    role: str

    def can(self, permission: str) -> bool:
        return permission in ROLE_PERMISSIONS.get(self.role, frozenset())


def hash_key(api_key: str) -> str:
    return "sha256:" + hashlib.sha256(api_key.encode("utf-8")).hexdigest()


class Authenticator:
    def __init__(self, keys: dict[str, dict], disabled: bool = False):
        for digest, meta in keys.items():
            if meta.get("role") not in ROLE_PERMISSIONS:
                raise ValueError(f"unknown role {meta.get('role')!r} for key {digest[:15]}…")
        self._keys = keys
        self.disabled = disabled

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Authenticator":
        env = os.environ if env is None else env
        disabled = env.get("AUTH_DISABLED", "").lower() in {"1", "true", "yes"}
        if disabled and env.get("ENVIRONMENT", "development").lower() == "production":
            raise RuntimeError("AUTH_DISABLED is not allowed when ENVIRONMENT=production")
        raw = env.get("AUTH_KEYS_JSON")
        if not raw and env.get("AUTH_KEYS_FILE"):
            raw = Path(env["AUTH_KEYS_FILE"]).read_text(encoding="utf-8")
        keys = json.loads(raw) if raw else {}
        if not keys and not disabled:
            raise RuntimeError("No API keys configured: set AUTH_KEYS_JSON / AUTH_KEYS_FILE "
                               "(or AUTH_DISABLED=true for local development only).")
        return cls(keys, disabled)

    def authenticate(self, api_key: str | None) -> Principal:
        if self.disabled:
            return Principal(user="dev-user", role="supervisor")
        if not api_key:
            raise AuthError("missing API key")
        meta = self._keys.get(hash_key(api_key))
        if not meta:
            raise AuthError("invalid API key")
        return Principal(user=meta["user"], role=meta["role"])


class RateLimiter:
    """Token bucket per user, in-process. Behind several tasks use the ALB/WAF or Redis instead."""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.capacity = max(1, per_minute)
        self.rate = self.capacity / 60.0
        self._clock = clock
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, user: str) -> bool:
        now = self._clock()
        with self._lock:
            tokens, last = self._state.get(user, (float(self.capacity), now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens < 1:
                self._state[user] = (tokens, now)
                return False
            self._state[user] = (tokens - 1, now)
            return True
