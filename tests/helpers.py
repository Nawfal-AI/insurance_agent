"""Shared test scaffolding. Plain functions (no pytest fixtures) so tests run under pytest *and* a bare interpreter."""
from __future__ import annotations

import json
import logging
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from insurance_agent.agent.runner import AgentRunner
from insurance_agent.config import load_config
from insurance_agent.mock_claims.server import make_server
from insurance_agent.observability.metrics import Metrics
from insurance_agent.observability.tracing import Tracer
from insurance_agent.rag.embeddings import HashingEmbedder
from insurance_agent.rag.retriever import Retriever
from insurance_agent.security.auth import Principal
from insurance_agent.security.pii import redact
from insurance_agent.service import AgentService
from insurance_agent.store import Store
from insurance_agent.tools.builtin import build_registry

logging.disable(logging.CRITICAL)

ALICE = Principal("alice", "caseworker")
BOB = Principal("bob", "supervisor")
CAROL = Principal("carol", "supervisor")
ROOT = Principal("root", "admin")


@contextmanager
def raises(exc_type, match: str | None = None):
    try:
        yield
    except exc_type as exc:
        if match is not None and match not in str(exc):
            raise AssertionError(f"{exc_type.__name__} raised but {match!r} not in {str(exc)!r}") from exc
        return
    raise AssertionError(f"{exc_type.__name__} not raised")


_retriever = None
_claims = None


def retriever() -> Retriever:
    global _retriever
    if _retriever is None:
        _retriever = Retriever.build(load_config(), HashingEmbedder(768), persist=False)
    return _retriever


def claims_server(token: str = "tok"):
    global _claims
    if _claims is None:
        _claims = make_server(token=token)
        threading.Thread(target=_claims.serve_forever, daemon=True).start()
    _claims.fail_next = 0
    return _claims


class FxStub(ThreadingHTTPServer):
    daemon_threads = True


def fx_server(rate="0.93", date="2026-12-09"):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = json.dumps({"amount": 1.0, "base": "EUR", "date": date, "rates": {"CHF": float(rate)}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = FxStub(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def make_config(**overrides):
    cfg = load_config()
    cfg.set("storage.database_path", ":memory:")
    cfg.set("llm.backoff_s", 0.0)
    cfg.set("tools.claims_api.base_url", f"http://127.0.0.1:{claims_server().server_address[1]}")
    for k, v in overrides.items():
        cfg.set(k.replace("__", "."), v)
    return cfg


class Env:
    """A fully wired agent with a ScriptedLLM and real retriever/tools/store (in-memory)."""

    def __init__(self, script, *, fallback=None, **cfg_overrides):
        from insurance_agent.llm.scripted import ScriptedLLM
        self.cfg = make_config(**cfg_overrides)
        self.store, self.metrics = Store(":memory:"), Metrics()
        self.tracer = Tracer(self.store.save_span, redact)
        self.llm = ScriptedLLM(script)
        self.fallback = ScriptedLLM(fallback) if fallback is not None else None
        self.registry = build_registry(self.cfg, retriever(), self.tracer, claims_token="tok")
        self.runner = AgentRunner(self.cfg, self.llm, self.registry, self.tracer, self.metrics, self.store,
                                  fallback_llm=self.fallback, sleep=lambda s: None, canary="CANARY-test")
        from insurance_agent.security.auth import RateLimiter
        self.service = AgentService(self.cfg, self.runner, self.store, self.metrics, self.tracer,
                                    RateLimiter(self.cfg.get("limits.rate_limit_per_min")), None, retriever(),
                                    self.registry)

    def run(self, question="q", principal=ALICE, history=None):
        return self.runner.start(question, history or [], principal)

    def spans(self, trace_id):
        return self.store.get_trace(trace_id)
