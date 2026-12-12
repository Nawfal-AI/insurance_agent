"""Resilient HTTP client for tool calls: host allow-list (SSRF guard), timeouts, bounded retries with
jittered backoff, circuit breaker, response-size cap, one tracing span per request."""
from __future__ import annotations

import json
import random
import threading
import time
from urllib.parse import urljoin, urlparse

import requests

from insurance_agent.observability.tracing import Tracer
from insurance_agent.tools.base import ToolError

MAX_BYTES = 1_000_000


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 5, cooldown_s: float = 30.0, clock=time.monotonic):
        self.threshold, self.cooldown, self._clock = failure_threshold, cooldown_s, clock
        self._failures, self._opened_at = 0, None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if self._clock() - self._opened_at >= self.cooldown:
                return True                      # half-open: let one probe through
            return False

    def record(self, ok: bool) -> None:
        with self._lock:
            if ok:
                self._failures, self._opened_at = 0, None
            else:
                self._failures += 1
                if self._failures >= self.threshold:
                    self._opened_at = self._clock()


class HttpClient:
    def __init__(self, base_url: str, allowed_hosts: list[str], tracer: Tracer, *, timeout_s: float = 5.0,
                 max_retries: int = 2, backoff_s: float = 0.2, breaker: CircuitBreaker | None = None,
                 default_headers: dict | None = None, sleep=time.sleep, session: requests.Session | None = None):
        self.base_url, self.allowed = base_url.rstrip("/") + "/", {h.lower() for h in allowed_hosts}
        self.tracer, self.timeout, self.max_retries, self.backoff = tracer, timeout_s, max_retries, backoff_s
        self.breaker = breaker or CircuitBreaker()
        self.headers, self._sleep = default_headers or {}, sleep
        self._s = session or requests.Session()

    def _url(self, path: str) -> str:
        url = urljoin(self.base_url, path.lstrip("/"))
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or (parsed.hostname or "").lower() not in self.allowed:
            raise ToolError(f"host {parsed.hostname!r} is not on the allow-list", "permission_denied")
        return url

    def request(self, method: str, path: str, *, params=None, json_body=None, headers=None,
                retry: bool | None = None) -> dict:
        url = self._url(path)
        retry = (method.upper() in ("GET", "HEAD")) if retry is None else retry
        attempts = 1 + (self.max_retries if retry else 0)
        with self.tracer.span("http.request", kind="http", method=method, host=urlparse(url).hostname,
                              path=urlparse(url).path) as span:
            if not self.breaker.allow():
                span.fail("circuit_open", "circuit breaker open for upstream")
                raise ToolError("upstream temporarily unavailable (circuit open)", "circuit_open")
            last = "unknown error"
            for attempt in range(1, attempts + 1):
                try:
                    resp = self._s.request(method, url, params=params, json=json_body, timeout=self.timeout,
                                           headers={**self.headers, **(headers or {})}, stream=True)
                    body, total = [], 0
                    for part in resp.iter_content(8192):
                        total += len(part)
                        if total > MAX_BYTES:
                            resp.close()
                            span.fail("upstream_error", "upstream response too large")
                            raise ToolError("upstream response too large", "upstream_error")
                        body.append(part)
                    body = b"".join(body)
                    span.set(status_code=resp.status_code, attempts=attempt)
                    if resp.status_code in (429, 500, 502, 503, 504):
                        last = f"HTTP {resp.status_code}"
                        self.breaker.record(False)
                    elif resp.status_code >= 400:
                        self.breaker.record(True)       # client error: upstream is healthy
                        detail = body[:200].decode("utf-8", "replace")
                        span.fail("upstream_error", f"HTTP {resp.status_code}: {detail}")
                        raise ToolError(f"upstream returned HTTP {resp.status_code}: {detail}", "upstream_error")
                    else:
                        self.breaker.record(True)
                        try:
                            return json.loads(body.decode("utf-8") or "{}")
                        except ValueError as exc:
                            span.fail("upstream_error", "upstream returned invalid JSON")
                            raise ToolError("upstream returned invalid JSON", "upstream_error") from exc
                except (requests.Timeout, requests.ConnectionError) as exc:
                    last = f"{type(exc).__name__}"
                    self.breaker.record(False)
                    span.set(last_error=last)
                if attempt < attempts:
                    self._sleep(self.backoff * (2 ** (attempt - 1)) * (0.5 + random.random()))
            span.fail("upstream_error", f"failed after {attempts} attempt(s): {last}")
            raise ToolError(f"upstream request failed after {attempts} attempt(s): {last}", "upstream_error")

    def get_json(self, path: str, **kw) -> dict:
        return self.request("GET", path, **kw)

    def post_json(self, path: str, body: dict, **kw) -> dict:
        return self.request("POST", path, json_body=body, **kw)
