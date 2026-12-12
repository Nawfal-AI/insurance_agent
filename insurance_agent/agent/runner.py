"""The agent loop: explicit, bounded, observable.

Per run:  LLM call -> (authorise -> validate -> [approval pause] -> execute with timeout) per tool call ->
repeat -> verify the final answer (one repair attempt) -> persist. Every step is a trace span; every
failure carries a stage so it can be attributed (see observability/tracing.STAGES).
"""
from __future__ import annotations

import contextvars
import json
import logging
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field

from insurance_agent.agent.prompts import REPAIR_TEMPLATE, build_system_prompt
from insurance_agent.agent.formatting import humanize_json_in_text
from insurance_agent.agent.verifier import verify_answer
from insurance_agent.llm.base import LLMError
from insurance_agent.llm.pricing import compute_cost
from insurance_agent.observability.logging import log_event
from insurance_agent.observability.tracing import Tracer, root_cause
from insurance_agent.security.auth import Principal
from insurance_agent.security.guardrails import new_canary, output_leaks, sanitize_untrusted
from insurance_agent.security.pii import redact
from insurance_agent.tools.base import ToolError, ToolResult, validate_args

log = logging.getLogger("insurance_agent.runner")


@dataclass
class RunResult:
    run_id: str
    trace_id: str
    status: str                      # completed | pending_approval | failed
    answer: str = ""
    grounded: bool | None = None
    citations: list[str] = field(default_factory=list)
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    failure_stage: str | None = None
    pending: dict | None = None
    flags: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    steps: int = 0

    def to_dict(self) -> dict:
        return self.__dict__.copy()


class _Abort(Exception):
    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage, self.message = stage, message


def _new_state(history: list[dict], question: str) -> dict:
    msgs = [{"role": h["role"], "content": h["content"]} for h in history]
    msgs.append({"role": "user", "content": question})
    return {"messages": msgs, "steps": 0, "chunks": {}, "evidence": [], "tool_trace": [], "repaired": False,
            "usage": {"input": 0, "output": 0, "cost": 0.0, "priced": True}, "pending": None, "flags": [],
            "active_ms": 0.0, "user_texts": [m["content"] for m in msgs if m["role"] == "user"],
            "model": ""}


class AgentRunner:
    def __init__(self, cfg, llm, registry, tracer: Tracer, metrics, store, *, fallback_llm=None,
                 sleep=time.sleep, canary: str | None = None):
        self.cfg, self.llm, self.fallback = cfg, llm, fallback_llm
        self.registry, self.tracer, self.metrics, self.store = registry, tracer, metrics, store
        self.canary = canary or new_canary()
        self.system = build_system_prompt(self.canary)
        self._sleep = sleep
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="tool")
        self.max_steps = cfg.get("limits.max_steps", 6)
        self.token_budget = cfg.get("limits.run_token_budget", 20000)
        self.out_cap = cfg.get("limits.max_tool_output_chars", 4000)
        self.fallback_msg = cfg.get("guardrails.fallback_message")

    # ------------------------------------------------------------------ public --
    def start(self, question: str, history: list[dict], principal: Principal, *, run_id: str | None = None,
              trace_id: str | None = None, flags: list[str] | None = None) -> RunResult:
        run_id, trace_id = run_id or uuid.uuid4().hex, trace_id or self.tracer.new_trace_id()
        turns = history[-self.cfg.get("limits.max_history_turns", 10):]
        turns = [{"role": "user" if t.get("role") == "user" else "assistant",
                  "content": str(t.get("content", ""))[:4000]} for t in turns]
        state = _new_state(turns, question)
        state["flags"] = list(flags or [])
        self.store.upsert_run(run_id, trace_id=trace_id, user=principal.user, role=principal.role, status="running",
                              question=redact(question), config_version=self.cfg.get("version"))
        return self._drive(run_id, trace_id, state, principal, resume=None)

    def resume(self, run_id: str, decision: str, approver: Principal, comment: str = "") -> RunResult:
        row = self.store.get_run(run_id)
        state = json.loads(row["state_json"])
        principal = Principal(row["user"], row["role"])
        return self._drive(run_id, row["trace_id"], state, principal,
                           resume={"decision": decision, "approver": approver.user, "comment": comment})

    # ------------------------------------------------------------------- loop ---
    def _drive(self, run_id, trace_id, state, principal, resume) -> RunResult:
        t0 = time.monotonic()
        failure: tuple[str, str] | None = None
        result: RunResult | None = None
        with self.tracer.span("run", kind="run", trace_id=trace_id, run_id=run_id, user=principal.user,
                              role=principal.role, resumed=resume is not None) as run_span:
            try:
                if resume:
                    self._apply_resume(state, principal, resume)
                result = self._loop(run_id, trace_id, state, principal)
            except _Abort as ab:
                failure = (ab.stage, ab.message)
                run_span.fail(ab.stage, ab.message)
            except Exception as exc:               # unexpected bug: never leak internals to the caller
                failure = ("internal_error", f"{type(exc).__name__}: {exc}")
                run_span.fail("internal_error", failure[1])
                log.exception("run %s crashed", run_id)
            state["active_ms"] += (time.monotonic() - t0) * 1000
            if result is None:
                result = RunResult(run_id, trace_id, "failed", answer=self.fallback_msg, failure_stage=failure[0])
            elif result.status == "pending_approval":
                run_span.set(outcome="pending_approval")
            result.run_id, result.trace_id = run_id, trace_id
            result.tool_calls = state["tool_trace"]
            result.usage = {"input_tokens": state["usage"]["input"], "output_tokens": state["usage"]["output"],
                            "cost_usd": round(state["usage"]["cost"], 6), "priced": state["usage"]["priced"]}
            result.flags = state["flags"]
            result.steps = state["steps"]
            result.latency_ms = round(state["active_ms"], 1)
            run_span.set(status=result.status, grounded=result.grounded, steps=result.steps,
                         cost_usd=result.usage["cost_usd"], tokens=state["usage"]["input"] + state["usage"]["output"])
        self._persist(result, state, failure)
        return result

    def _loop(self, run_id, trace_id, state, principal) -> RunResult:
        while True:
            queue_result = self._process_pending_queue(run_id, state, principal)
            if queue_result:
                return queue_result
            if state["steps"] >= self.max_steps:
                raise _Abort("max_steps", f"no final answer after {self.max_steps} steps")
            used = state["usage"]["input"] + state["usage"]["output"]
            if used >= self.token_budget:
                raise _Abort("budget_exceeded", f"run token budget {self.token_budget} exhausted")

            resp = self._call_llm(state, principal)
            state["steps"] += 1
            if resp.tool_calls:
                calls = [{"id": c.id, "name": c.name, "args": c.args} for c in resp.tool_calls]
                state["messages"].append({"role": "assistant", "content": resp.text, "tool_calls": calls})
                cap = self.cfg.get("limits.max_tool_calls_per_step", 4)
                state["queue"] = calls[:cap]
                for extra in calls[cap:]:
                    self._append_tool(state, extra, "ERROR[too_many_calls]: call limit per step exceeded; retry one at a time.")
                continue
            final = self._finalise_answer(state, resp.text)
            if final is None:                      # verification failed; repair prompt queued, loop again
                continue
            return final

    # ---------------------------------------------------------------- LLM call ---
    def _call_llm(self, state, principal):
        tools = self.registry.schemas_for(principal.role)
        retries, backoff = self.cfg.get("llm.max_retries", 2), self.cfg.get("llm.backoff_s", 0.5)
        clients = [c for c in (self.llm, self.fallback) if c is not None]
        last: LLMError | None = None
        for ci in range(state.get("client_idx", 0), len(clients)):   # sticky: don't re-probe a dead primary each step
            client = clients[ci]
            for attempt in range(1 + retries):
                with self.tracer.span("llm.call", kind="llm", provider=client.provider, model=client.model,
                                      attempt=attempt + 1, step=state["steps"] + 1, fallback=ci > 0) as span:
                    t = time.monotonic()
                    try:
                        resp = client.generate(self.system, state["messages"], tools)
                    except LLMError as exc:
                        stage = "llm_timeout" if exc.timeout else "llm_error"
                        span.fail(stage, str(exc), transient=exc.transient)
                        self.metrics.inc("llm_errors_total", provider=client.provider, stage=stage)
                        last = exc
                    else:
                        cost, priced = compute_cost(resp.model or client.model, resp.usage,
                                                    self.cfg.get("llm.pricing_usd_per_mtok", {}))
                        u = state["usage"]
                        u["input"] += resp.usage.input_tokens
                        u["output"] += resp.usage.output_tokens
                        u["cost"] += cost
                        u["priced"] = u["priced"] and priced
                        state["model"] = resp.model or client.model
                        state["client_idx"] = ci
                        span.set(input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                                 cost_usd=round(cost, 6), tool_calls=len(resp.tool_calls),
                                 latency_ms=round((time.monotonic() - t) * 1000, 1))
                        self.metrics.inc("llm_calls_total", provider=client.provider, model=state["model"])
                        self.metrics.inc("llm_tokens_total", resp.usage.input_tokens, direction="input")
                        self.metrics.inc("llm_tokens_total", resp.usage.output_tokens, direction="output")
                        self.metrics.inc("llm_cost_usd_total", cost)
                        if not priced:
                            self.metrics.inc("llm_unpriced_calls_total", model=state["model"])
                        self.metrics.observe("llm_latency_ms", (time.monotonic() - t) * 1000, provider=client.provider)
                        return resp
                if last and not last.transient:
                    break                                  # permanent error: don't retry same client
                if attempt < retries:
                    self._sleep(backoff * (2 ** attempt))
        assert last is not None
        raise _Abort("llm_timeout" if last.timeout else "llm_error", str(last))

    # ------------------------------------------------------------------ tools ----
    def _append_tool(self, state, call: dict, content: str) -> None:
        state["messages"].append({"role": "tool", "tool_call_id": call["id"], "name": call["name"], "content": content})

    def _process_pending_queue(self, run_id, state, principal) -> RunResult | None:
        queue = state.get("queue") or []
        while queue:
            call = queue[0]
            tool = self.registry.get(call["name"])
            needs_approval = bool(tool and tool.requires_approval and principal.role in tool.allowed_roles)
            if needs_approval and not call.get("approved"):
                # validate before bothering a human
                try:
                    clean = validate_args(tool.parameters, call["args"])
                except ToolError as exc:
                    queue.pop(0)
                    self._record_failure(state, call, exc.stage, str(exc))
                    continue
                state["queue"] = queue
                state["pending"] = {"tool": call["name"], "args": clean, "call_id": call["id"],
                                    "requested_by": principal.user}
                self.store.audit(principal.user, principal.role, "approval.requested", run_id, "pending",
                                 tool=call["name"], args=redact(json.dumps(clean)))
                self.metrics.inc("approvals_total", decision="requested", tool=call["name"])
                return RunResult(run_id, "", "pending_approval", pending=state["pending"])
            queue.pop(0)
            self._execute(run_id, state, principal, call)
        state["queue"] = []
        return None

    def _apply_resume(self, state, principal, resume) -> None:
        pend, queue = state.get("pending"), state.get("queue") or []
        if not pend or not queue:
            raise _Abort("internal_error", "run has no pending approval")
        call = queue[0]
        decision = resume["decision"]
        with self.tracer.span("approval", kind="approval", tool=pend["tool"], decision=decision,
                              approver=resume["approver"]) as span:
            if decision == "approve":
                call["approved"] = True
                call["approved_by"] = resume["approver"]
            else:
                queue.pop(0)
                span.fail("approval_rejected", f"rejected by {resume['approver']}: {resume.get('comment', '')}")
                self._append_tool(state, call, "REJECTED: a supervisor rejected this action"
                                  + (f" ({resume['comment']})" if resume.get("comment") else "")
                                  + ". The action was NOT performed.")
                state["tool_trace"].append({"tool": call["name"], "tool_input": call["args"], "observation": "rejected by supervisor",
                                            "status": "rejected", "latency_ms": 0, "approved_by": None})
        state["pending"] = None
        state["queue"] = queue

    def _record_failure(self, state, call, stage: str, message: str, latency_ms: float = 0.0) -> None:
        self.metrics.inc("tool_calls_total", tool=call["name"], outcome=stage)
        self._append_tool(state, call, f"ERROR[{stage}]: {message}")
        state["tool_trace"].append({"tool": call["name"], "tool_input": call["args"], "observation": f"ERROR[{stage}]: {message}",
                                    "status": "error", "stage": stage, "latency_ms": latency_ms})

    def _execute(self, run_id, state, principal, call: dict) -> None:
        name = call["name"]
        with self.tracer.span(f"tool.{name}", kind="tool", tool=name, args=call["args"],
                              approved_by=call.get("approved_by")) as span:
            tool = self.registry.get(name)
            if tool is None:
                span.fail("tool_unknown", f"unknown tool {name!r}")
                self._record_failure(state, call, "tool_unknown", f"no such tool '{name}'")
                return
            if principal.role not in tool.allowed_roles:
                span.fail("permission_denied", f"role {principal.role} may not call {name}")
                self.store.audit(principal.user, principal.role, "tool.denied", run_id, "denied", tool=name)
                self.metrics.inc("guardrail_events_total", kind="permission_denied")
                self._record_failure(state, call, "permission_denied", f"you are not permitted to use '{name}'")
                return
            try:
                args = validate_args(tool.parameters, call["args"])
            except ToolError as exc:
                span.fail(exc.stage, str(exc))
                self._record_failure(state, call, exc.stage, str(exc))
                return

            t = time.monotonic()
            ctx = contextvars.copy_context()
            fut = self._pool.submit(ctx.run, tool.handler, **args)
            try:
                out = fut.result(timeout=tool.timeout_s)
            except FutureTimeout:
                fut.cancel()
                span.fail("tool_timeout", f"{name} exceeded {tool.timeout_s}s")
                self._record_failure(state, call, "tool_timeout", f"{name} timed out", (time.monotonic() - t) * 1000)
                return
            except ToolError as exc:
                span.fail(exc.stage, str(exc))
                self._record_failure(state, call, exc.stage, str(exc), (time.monotonic() - t) * 1000)
                return
            except Exception as exc:
                span.fail("tool_error", f"{type(exc).__name__}: {exc}")
                self._record_failure(state, call, "tool_error", "internal tool failure", (time.monotonic() - t) * 1000)
                return

            latency = (time.monotonic() - t) * 1000
            res = out if isinstance(out, ToolResult) else ToolResult(str(out))
            text, changed = sanitize_untrusted(res.text[: self.out_cap])
            if changed:
                state["flags"].append("injection_in_tool_output")
                self.metrics.inc("guardrail_events_total", kind="injection_in_tool_output")
                span.set(sanitized=True)
            state["chunks"].update(res.meta.get("chunks", {}))
            state["evidence"].append(text)
            if res.meta.get("empty"):
                span.set(empty=True)
                self.metrics.inc("retrieval_empty_total")
            if tool.writes:
                self.store.audit(principal.user, principal.role, "tool.write", run_id, "ok", tool=name,
                                 args=redact(json.dumps(args)), approved_by=call.get("approved_by"))
            span.set(latency_ms=round(latency, 1), output_chars=len(text))
            self.metrics.inc("tool_calls_total", tool=name, outcome="ok")
            self.metrics.observe("tool_latency_ms", latency, tool=name)
            self._append_tool(state, call, text)
            state["tool_trace"].append({"tool": name, "tool_input": args, "observation": text, "status": "ok",
                                        "latency_ms": round(latency, 1), "approved_by": call.get("approved_by")})

    # ---------------------------------------------------------- final answer ------
    def _finalise_answer(self, state, answer: str) -> RunResult | None:
        run_id = ""  # filled by caller
        answer = humanize_json_in_text(answer)      # raw JSON from a tool result must never reach the user
        with self.tracer.span("verify", kind="verify") as span:
            if output_leaks(answer, self.canary):
                span.fail("output_blocked", "system prompt canary found in answer")
                self.metrics.inc("guardrail_events_total", kind="prompt_leak")
                state["flags"].append("prompt_leak_blocked")
                return RunResult(run_id, "", "completed", answer=self.fallback_msg, grounded=False,
                                 failure_stage="output_blocked")
            v = verify_answer(
                answer, chunks=state["chunks"], evidence_texts=state["evidence"],
                user_texts=state["user_texts"], tools_used=bool(state["tool_trace"]),
                require_citations=self.cfg.get("guardrails.require_citations", True))
            span.set(ok=v.ok, issues=v.issues, citations=v.citations, repaired=state["repaired"])
            self.metrics.inc("grounding_checks_total", result="pass" if v.ok else "fail",
                             repaired=str(state["repaired"]).lower())
            if v.ok:
                return RunResult(run_id, "", "completed", answer=answer, grounded=True, citations=v.citations)
            span.fail("grounding_failed", v.message(), unverified_answer=answer)
            if not state["repaired"]:
                state["repaired"] = True
                state["messages"].append({"role": "assistant", "content": answer})
                state["messages"].append({"role": "user", "content": REPAIR_TEMPLATE.format(issues=v.message())})
                return None
            return RunResult(run_id, "", "completed", answer=self.fallback_msg, grounded=False,
                             failure_stage="grounding_failed", citations=[])

    # ------------------------------------------------------------- persistence -----
    def _persist(self, result: RunResult, state: dict, failure) -> None:
        stage = result.failure_stage or (failure[0] if failure else None)
        result.failure_stage = stage
        row = dict(status=result.status, answer=redact(result.answer) if result.answer else None,
                   grounded=None if result.grounded is None else int(result.grounded), failure_stage=stage,
                   error=redact(failure[1]) if failure else None, latency_ms=result.latency_ms, steps=state["steps"],
                   input_tokens=state["usage"]["input"], output_tokens=state["usage"]["output"],
                   cost_usd=round(state["usage"]["cost"], 6), priced=int(state["usage"]["priced"]),
                   tool_calls=len(state["tool_trace"]), model=state.get("model", ""))
        if result.status == "pending_approval":
            row["state_json"] = json.dumps(state)           # needed to resume; cleared on completion
            row["pending_json"] = json.dumps(result.pending)
        else:
            row["state_json"], row["pending_json"] = None, None
            row["result_json"] = json.dumps(result.to_dict(), default=str)
        self.store.upsert_run(result.run_id, **row)
        if result.status != "pending_approval":
            self._record_metrics(result, state)

    def _record_metrics(self, r: RunResult, state: dict) -> None:
        from insurance_agent.observability.logging import emit_emf
        outcome = "ok" if r.status == "completed" and r.grounded else ("ungrounded" if r.status == "completed" else "error")
        self.metrics.inc("runs_total", outcome=outcome, stage=r.failure_stage or "none")
        self.metrics.observe("run_latency_ms", r.latency_ms)
        emit_emf(logging.getLogger("insurance_agent.emf"), {
            "run_latency_ms": (r.latency_ms, "Milliseconds"), "run_cost_usd": (r.usage["cost_usd"], "None"),
            "run_tokens": (state["usage"]["input"] + state["usage"]["output"], "Count"),
            "run_error": (1 if r.status == "failed" else 0, "Count"),
            "run_grounded": (1 if r.grounded else 0, "Count"), "tool_calls": (len(state["tool_trace"]), "Count"),
        }, {"Service": "insurance-agent"})
        if r.status == "failed" or r.failure_stage:
            spans = self.store.get_trace(r.trace_id)
            cause = root_cause(spans)
            log_event(logging.getLogger("insurance_agent.failure"), "run_failure", level=logging.WARNING,
                      run_id=r.run_id, trace_id=r.trace_id, stage=r.failure_stage,
                      root_cause_span=cause["name"] if cause else None,
                      root_cause_message=cause["error"]["message"] if cause and cause["error"] else None)
