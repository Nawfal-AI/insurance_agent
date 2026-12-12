"""Minimal span tracer that makes failures attributable to a specific step.

Every run produces a tree:  run -> llm.call / tool.<name> / verify -> http ...
A span that fails records *where* (span name) and *why* (failure_stage + error).
`root_cause()` walks the tree and returns the deepest, earliest failing span.
"""
from __future__ import annotations

import contextvars
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable

_current: contextvars.ContextVar["Span | None"] = contextvars.ContextVar("current_span", default=None)

# Canonical failure stages (also used as metric labels and in the runbook).
STAGES = (
    "input_rejected", "rate_limited", "budget_exceeded", "llm_error", "llm_timeout",
    "tool_unknown", "permission_denied", "invalid_args", "tool_error", "tool_timeout",
    "upstream_error", "circuit_open", "retrieval_empty", "grounding_failed",
    "approval_rejected", "max_steps", "output_blocked", "internal_error",
)


def _short(text: str, n: int = 300) -> str:
    text = str(text)
    return text if len(text) <= n else text[: n - 1] + "…"


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    kind: str
    start_ts: float
    end_ts: float | None = None
    status: str = "ok"
    attrs: dict = field(default_factory=dict)
    error: dict | None = None

    def set(self, **attrs) -> None:
        self.attrs.update(attrs)

    def fail(self, stage: str, message: str, **extra) -> None:
        self.status = "error"
        self.error = {"stage": stage, "message": _short(message), **extra}

    def to_dict(self) -> dict:
        return {
            "trace_id": self.trace_id, "span_id": self.span_id, "parent_id": self.parent_id,
            "name": self.name, "kind": self.kind, "start_ts": self.start_ts, "end_ts": self.end_ts,
            "duration_ms": round(((self.end_ts or time.time()) - self.start_ts) * 1000, 2),
            "status": self.status, "attrs": self.attrs, "error": self.error,
        }


class Tracer:
    def __init__(self, sink: Callable[[dict], None] | None = None, redact: Callable[[str], str] = lambda s: s):
        self._sink = sink or (lambda d: None)
        self._redact = redact

    @staticmethod
    def new_trace_id() -> str:
        return uuid.uuid4().hex

    def _clean(self, value):
        if isinstance(value, str):
            return _short(self._redact(value), 1000)
        if isinstance(value, dict):
            return {k: self._clean(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self._clean(v) for v in value]
        return value

    @contextmanager
    def span(self, name: str, kind: str = "internal", trace_id: str | None = None, **attrs):
        parent = _current.get()
        span = Span(
            trace_id=trace_id or (parent.trace_id if parent else self.new_trace_id()),
            span_id=uuid.uuid4().hex[:16],
            parent_id=parent.span_id if parent else None,
            name=name, kind=kind, start_ts=time.time(), attrs=dict(attrs),
        )
        token = _current.set(span)
        try:
            yield span
        except BaseException as exc:  # record then re-raise; never swallow
            if span.status != "error":
                span.fail("internal_error", f"{type(exc).__name__}: {exc}", exc_type=type(exc).__name__)
            raise
        finally:
            span.end_ts = time.time()
            _current.reset(token)
            d = span.to_dict()
            d["attrs"] = self._clean(d["attrs"])
            if d["error"]:
                d["error"] = self._clean(d["error"])
            self._sink(d)


def current_span() -> Span | None:
    return _current.get()


def root_cause(spans: list[dict]) -> dict | None:
    """Deepest failing span (no failing descendants); earliest first if several."""
    errors = [s for s in spans if s.get("status") == "error"]
    if not errors:
        return None
    parents_of_errors = {s["parent_id"] for s in errors if s.get("parent_id")}
    # ancestors of any failing span are "symptoms", not causes
    by_id = {s["span_id"]: s for s in spans}
    ancestors = set()
    for s in errors:
        pid = s.get("parent_id")
        while pid and pid in by_id:
            ancestors.add(pid)
            pid = by_id[pid].get("parent_id")
    leaves = [s for s in errors if s["span_id"] not in ancestors and s["span_id"] not in parents_of_errors]
    pool = leaves or errors
    return sorted(pool, key=lambda s: s["start_ts"])[0]


def render_tree(spans: list[dict]) -> str:
    children: dict[str | None, list[dict]] = {}
    for s in sorted(spans, key=lambda s: s["start_ts"]):
        children.setdefault(s.get("parent_id"), []).append(s)
    cause = root_cause(spans)
    lines: list[str] = []

    def walk(pid, depth):
        for s in children.get(pid, []):
            mark = "✗" if s["status"] == "error" else "✓"
            tag = "  <= ROOT CAUSE" if cause and s["span_id"] == cause["span_id"] else ""
            err = f"  [{s['error']['stage']}: {s['error']['message']}]" if s.get("error") else ""
            lines.append(f"{'  ' * depth}{mark} {s['name']} ({s['duration_ms']} ms){err}{tag}")
            walk(s["span_id"], depth + 1)

    walk(None, 0)
    return "\n".join(lines)
