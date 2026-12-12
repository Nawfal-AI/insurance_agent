"""Application service: the only place that combines auth, limits, budgets, the agent and the store.
Framework-agnostic (no FastAPI imports) so it is fully unit-testable."""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone

from insurance_agent.config import Config, load_config
from insurance_agent.monitoring import compute_status
from insurance_agent.observability.logging import configure_logging, log_event
from insurance_agent.observability.metrics import Metrics
from insurance_agent.observability.tracing import Tracer, render_tree, root_cause
from insurance_agent.security.auth import Authenticator, Principal, RateLimiter
from insurance_agent.security.guardrails import check_input
from insurance_agent.security.pii import redact
from insurance_agent.store import Store

log = logging.getLogger("insurance_agent.service")


class ServiceError(Exception):
    status = 500
    code = "internal_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class BadRequest(ServiceError):
    status, code = 400, "bad_request"


class Forbidden(ServiceError):
    status, code = 403, "forbidden"


class NotFound(ServiceError):
    status, code = 404, "not_found"


class Conflict(ServiceError):
    status, code = 409, "conflict"


class RateLimited(ServiceError):
    status, code = 429, "rate_limited"


class BudgetExceeded(ServiceError):
    status, code = 429, "budget_exceeded"


def _day_start_utc() -> float:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


class AgentService:
    def __init__(self, cfg: Config, runner, store: Store, metrics: Metrics, tracer: Tracer, limiter: RateLimiter,
                 authenticator: Authenticator | None = None, retriever=None, registry=None):
        self.cfg, self.runner, self.store, self.metrics = cfg, runner, store, metrics
        self.tracer, self.limiter, self.auth = tracer, limiter, authenticator
        self.retriever, self.registry = retriever, registry

    # ----------------------------------------------------------- composition root --
    @classmethod
    def build(cls, cfg: Config | None = None, env: dict | None = None, *, llm=None, embedder=None) -> "AgentService":
        from insurance_agent.agent.runner import AgentRunner
        from insurance_agent.llm.langchain_adapter import make_client
        from insurance_agent.rag.embeddings import make_embedder
        from insurance_agent.rag.retriever import Retriever
        from insurance_agent.tools.builtin import build_registry

        env = os.environ if env is None else env
        configure_logging()
        cfg = cfg or load_config(env=env)
        store = Store(cfg.resolve_path("storage.database_path") if cfg.get("storage.database_path") != ":memory:" else ":memory:")
        metrics = _declare(Metrics())

        def sink(span: dict) -> None:
            try:
                store.save_span(span)
                log_event(logging.getLogger("insurance_agent.trace"), "span", **{
                    k: span[k] for k in ("trace_id", "span_id", "parent_id", "name", "duration_ms", "status")},
                    attrs=json.dumps(span["attrs"], default=str)[:1500],
                    error=json.dumps(span["error"]) if span["error"] else None)
            except Exception:                                    # tracing must never break a request
                log.exception("failed to record span")

        tracer = Tracer(sink, redact)
        llm = llm or make_client(cfg)
        fb_name = cfg.get("llm.fallback_provider")
        fallback = make_client(cfg, fb_name) if fb_name else None
        retriever = Retriever.build(cfg, embedder or make_embedder(cfg))
        registry = build_registry(cfg, retriever, tracer, claims_token=env.get("CLAIMS_API_TOKEN", ""))
        runner = AgentRunner(cfg, llm, registry, tracer, metrics, store, fallback_llm=fallback)
        auth = Authenticator.from_env(env)
        return cls(cfg, runner, store, metrics, tracer, RateLimiter(cfg.get("limits.rate_limit_per_min", 20)),
                   auth, retriever, registry)

    # ------------------------------------------------------------------ helpers ---
    def authenticate(self, api_key: str | None) -> Principal:
        return self.auth.authenticate(api_key)

    def _require(self, principal: Principal, permission: str) -> None:
        if not principal.can(permission):
            self.store.audit(principal.user, principal.role, "authz.denied", permission, "denied")
            self.metrics.inc("guardrail_events_total", kind="authz_denied")
            raise Forbidden(f"role '{principal.role}' lacks permission '{permission}'")

    # ---------------------------------------------------------------------- ask ---
    def ask(self, principal: Principal, question: str, history: list[dict] | None = None) -> dict:
        self._require(principal, "ask")
        if not self.limiter.allow(principal.user):
            self.metrics.inc("guardrail_events_total", kind="rate_limited")
            raise RateLimited("rate limit exceeded; retry shortly")
        check = check_input(question, max_chars=self.cfg.get("limits.max_question_chars", 2000),
                            block_injection=self.cfg.get("guardrails.block_prompt_injection", False))
        if check.flags:
            self.metrics.inc("guardrail_events_total", kind="prompt_injection_suspected")
        if not check.allowed:
            self.metrics.inc("guardrail_events_total", kind="input_rejected")
            self.store.audit(principal.user, principal.role, "ask.rejected", None, "rejected", reason=check.reason)
            raise BadRequest(check.reason)
        cap = self.cfg.get("limits.user_daily_cost_usd", 0)
        if cap and self.store.user_cost_since(principal.user, _day_start_utc()) >= cap:
            self.metrics.inc("guardrail_events_total", kind="budget_exceeded")
            raise BudgetExceeded("daily cost budget for this user is exhausted")
        result = self.runner.start(question, history or [], principal, flags=check.flags)
        return self._public(result.to_dict())

    @staticmethod
    def _public(d: dict) -> dict:
        d = dict(d)
        d["tool_calls"] = [{k: v for k, v in tc.items() if k in ("tool", "tool_input", "observation", "status",
                                                                  "latency_ms", "approved_by")} for tc in d.get("tool_calls", [])]
        return d

    # ---------------------------------------------------------------- approvals ---
    def list_pending(self, principal: Principal) -> list[dict]:
        self._require(principal, "approvals:read")
        out = []
        for r in self.store.pending_approvals():
            out.append({"run_id": r["run_id"], "trace_id": r["trace_id"], "requested_by": r["user"],
                        "requested_at": r["created_at"], "action": json.loads(r["pending_json"] or "{}")})
        return out

    def decide_approval(self, principal: Principal, run_id: str, decision: str, comment: str = "") -> dict:
        self._require(principal, "approvals:decide")
        if decision not in ("approve", "reject"):
            raise BadRequest("decision must be 'approve' or 'reject'")
        row = self.store.get_run(run_id)
        if not row:
            raise NotFound("run not found")
        if row["status"] != "pending_approval":
            raise Conflict(f"run is '{row['status']}', not awaiting approval")
        if row["user"] == principal.user and not self.cfg.get("tools.allow_self_approval", False):
            self.store.audit(principal.user, principal.role, "approval.self_denied", run_id, "denied")
            raise Forbidden("four-eyes principle: you cannot approve your own request")
        if not self.store.claim_pending(run_id):
            raise Conflict("this approval was already decided")
        comment = redact(comment or "")[:500]
        self.store.audit(principal.user, principal.role, f"approval.{decision}", run_id, "ok", comment=comment)
        self.metrics.inc("approvals_total", decision=decision, tool=json.loads(row["pending_json"] or "{}").get("tool", ""))
        result = self.runner.resume(run_id, decision, principal, comment)
        return self._public(result.to_dict())

    # ------------------------------------------------------------ runs / traces ---
    def get_run(self, principal: Principal, run_id: str) -> dict:
        row = self.store.get_run(run_id)
        if not row:
            raise NotFound("run not found")
        if row["user"] != principal.user:
            self._require(principal, "runs:read:all")
        else:
            self._require(principal, "runs:read:own")
        if row["status"] in ("pending_approval", "resuming", "running"):
            return {"run_id": run_id, "trace_id": row["trace_id"], "status": row["status"],
                    "pending": json.loads(row["pending_json"]) if row["pending_json"] else None}
        if row["result_json"]:
            return self._public(json.loads(row["result_json"]))
        return {"run_id": run_id, "trace_id": row["trace_id"], "status": row["status"],
                "answer": None, "note": "answer text purged after retention period"}

    def get_trace(self, principal: Principal, trace_id: str) -> dict:
        self._require(principal, "traces:read")
        spans = self.store.get_trace(trace_id)
        if not spans:
            raise NotFound("trace not found")
        cause = root_cause(spans)
        return {"trace_id": trace_id, "spans": spans, "root_cause": cause, "tree": render_tree(spans)}

    # ----------------------------------------------------------------- feedback ---
    def feedback(self, principal: Principal, run_id: str, rating: str, comment: str | None) -> dict:
        self._require(principal, "feedback")
        if rating not in ("up", "down"):
            raise BadRequest("rating must be 'up' or 'down'")
        row = self.store.get_run(run_id)
        if not row:
            raise NotFound("run not found")
        if row["user"] != principal.user:
            self._require(principal, "runs:read:all")
        self.store.add_feedback(run_id, principal.user, rating, redact(comment or "")[:500] or None)
        self.metrics.inc("feedback_total", rating=rating)
        return {"ok": True}

    # --------------------------------------------------------------- monitoring ---
    def monitoring_status(self, principal: Principal) -> dict:
        self._require(principal, "monitoring:read")
        return compute_status(self.store, self.cfg)

    def metrics_text(self, principal: Principal | None) -> str:
        if principal is not None:
            self._require(principal, "metrics:read")
        return self.metrics.render_prometheus()

    def ready(self) -> dict:
        checks = {"store": False, "index": False, "llm": self.runner.llm is not None}
        try:
            checks["store"] = self.store.ping()
        except Exception:
            pass
        checks["index"] = bool(self.retriever and self.retriever.chunks)
        pricing = self.cfg.get("llm.pricing_usd_per_mtok", {})
        model = getattr(self.runner.llm, "model", "")
        priced = bool(pricing.get(model, {}).get("input") or pricing.get(model, {}).get("output"))
        return {"ready": all(checks.values()), "checks": checks, "pricing_configured": priced,
                "model": model, "config_version": self.cfg.get("version")}

    def purge_retention(self) -> int:
        return self.store.purge_text_older_than(self.cfg.get("storage.retention_days", 30))


def _declare(m: Metrics) -> Metrics:
    for name, text in {
        "runs_total": "Agent runs by outcome and failure stage",
        "run_latency_ms": "End-to-end active run latency (excludes time waiting for approval)",
        "llm_calls_total": "LLM calls", "llm_tokens_total": "LLM tokens by direction",
        "llm_cost_usd_total": "Estimated LLM spend in USD (0 if pricing not configured)",
        "llm_unpriced_calls_total": "LLM calls for models without a configured price",
        "llm_errors_total": "LLM call failures", "llm_latency_ms": "LLM call latency",
        "tool_calls_total": "Tool calls by outcome", "tool_latency_ms": "Tool latency",
        "grounding_checks_total": "Answer verification results", "retrieval_empty_total": "Searches with no relevant clause",
        "approvals_total": "Approval lifecycle events", "feedback_total": "User feedback",
        "guardrail_events_total": "Guardrail / authorization events",
        "http_requests_total": "HTTP requests", "http_request_latency_ms": "HTTP request latency",
    }.items():
        m.describe(name, text)
    return m
