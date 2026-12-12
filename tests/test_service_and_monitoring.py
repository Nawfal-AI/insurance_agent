import time

from insurance_agent.llm.langchain_adapter import LangChainClient, extract_text
from insurance_agent.llm.base import LLMError
from insurance_agent.llm.scripted import text
from insurance_agent.monitoring import compute_status, percentile
from insurance_agent.service import BadRequest, BudgetExceeded, Forbidden, NotFound, RateLimited
from tests.helpers import ALICE, BOB, ROOT, Env, raises


def test_input_rejected_and_audited():
    env = Env([])
    with raises(BadRequest):
        env.service.ask(ALICE, "   ")
    assert env.store.audit_rows()[0]["action"] == "ask.rejected"


def test_rate_limit_applies_per_user():
    env = Env([text("Hello, how can I help?")] * 3, **{"limits__rate_limit_per_min": 1})
    env.service.limiter = type(env.service.limiter)(1)
    env.service.ask(ALICE, "hi")
    with raises(RateLimited):
        env.service.ask(ALICE, "hi again")
    env.service.ask(BOB, "hi")                       # other users unaffected


def test_daily_cost_budget_blocks_further_requests():
    env = Env([text("Hello, how can I help?")] * 2,
              **{"limits__user_daily_cost_usd": 0.001, "llm__pricing_usd_per_mtok": {"scripted": {"input": 100.0, "output": 100.0}}})
    env.service.ask(ALICE, "hi")                     # costs 120 tokens * 100/1e6 = 0.012 > cap
    with raises(BudgetExceeded):
        env.service.ask(ALICE, "hi again")


def test_runs_are_private_to_owner_unless_supervisor():
    env = Env([text("Hello, how can I help?")])
    out = env.service.ask(ALICE, "hi")
    assert env.service.get_run(ALICE, out["run_id"])["status"] == "completed"
    assert env.service.get_run(BOB, out["run_id"])["run_id"] == out["run_id"]
    from insurance_agent.security.auth import Principal
    with raises(Forbidden):
        env.service.get_run(Principal("mallory", "caseworker"), out["run_id"])
    with raises(NotFound):
        env.service.get_run(ALICE, "nope")


def test_trace_access_is_restricted_and_includes_root_cause():
    env = Env([LLMError("boom", transient=False)])
    out = env.service.ask(ALICE, "hi")
    assert out["status"] == "failed" and out["failure_stage"] == "llm_error"
    with raises(Forbidden):
        env.service.get_trace(ALICE, out["trace_id"])
    t = env.service.get_trace(BOB, out["trace_id"])
    assert t["root_cause"]["name"] == "llm.call" and "ROOT CAUSE" in t["tree"]


def test_feedback_validation_and_metric():
    env = Env([text("Hello, how can I help?")])
    out = env.service.ask(ALICE, "hi")
    with raises(BadRequest):
        env.service.feedback(ALICE, out["run_id"], "meh", None)
    env.service.feedback(ALICE, out["run_id"], "down", "wrong, my AHV 756.1234.5678.97")
    assert env.store.feedback_since(0)["down"] == 1
    assert env.metrics.counter_value("feedback_total", rating="down") == 1


def test_monitoring_alerts_on_latency_grounding_cost_and_feedback():
    env = Env([], **{"slo__min_samples": 5, "slo__p95_latency_ms": 1000, "slo__max_avg_cost_usd": 0.01})
    for i in range(10):
        env.store.upsert_run(f"r{i}", trace_id="t", user="u", role="caseworker", status="completed",
                             grounded=1 if i < 6 else 0, latency_ms=5000 if i >= 8 else 100, cost_usd=0.05, priced=1,
                             steps=2, input_tokens=10, output_tokens=5, tool_calls=1)
    for _ in range(12):
        env.store.add_feedback("r0", "u", "down", None)
    st = compute_status(env.store, env.cfg)
    names = {a["name"] for a in st["alerts"]}
    assert {"latency_p95", "grounded_rate", "avg_cost", "user_feedback"} <= names
    assert st["healthy"] is False and st["grounded_rate"] == 0.6
    assert env.service.monitoring_status(ROOT)["runs"] == 10
    with raises(Forbidden):
        env.service.monitoring_status(ALICE)


def test_monitoring_flags_unpriced_models_and_reports_insufficient_data():
    env = Env([text("Hello, how can I help?")])
    env.service.ask(ALICE, "hi")
    st = env.service.monitoring_status(ROOT)
    assert st["insufficient_data"] and any(a["name"] == "pricing_unconfigured" for a in st["alerts"])


def test_percentile_nearest_rank():
    assert percentile([], 95) is None
    assert percentile(list(range(1, 101)), 95) == 95 and percentile([5], 99) == 5


def test_retention_purges_text_but_keeps_metrics():
    env = Env([text("Hello, how can I help?")])
    out = env.service.ask(ALICE, "hi")
    env.store._exec("UPDATE runs SET created_at=? WHERE run_id=?", (time.time() - 40 * 86400, out["run_id"]))
    assert env.service.purge_retention() == 1
    row = env.store.get_run(out["run_id"])
    assert row["question"] is None and row["answer"] is None and row["latency_ms"] is not None
    assert "purged" in env.service.get_run(ALICE, out["run_id"])["note"]


# ---- LangChain adapter against a fake chat model ----------------------------------------------
class FakeMsg:
    def __init__(self, content="", tool_calls=None, usage=None):
        self.content, self.tool_calls, self.usage_metadata = content, tool_calls or [], usage


class FakeChat:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.seen, self.bound = reply, exc, None, None

    def bind_tools(self, tools):
        self.bound = tools
        return self

    def invoke(self, msgs):
        self.seen = msgs
        if self.exc:
            raise self.exc
        return self.reply


def test_adapter_translates_messages_tools_usage():
    chat = FakeChat(FakeMsg([{"type": "text", "text": "hi"}], [{"name": "calculate", "args": {"expression": "1+1"}, "id": "x"}],
                            {"input_tokens": 11, "output_tokens": 7}))
    c = LangChainClient("fake", "m", chat)
    msgs = [{"role": "user", "content": "q"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a", "name": "t", "args": {"k": 1}}]},
            {"role": "tool", "tool_call_id": "a", "name": "t", "content": "res"}]
    r = c.generate("SYS", msgs, [{"type": "function", "function": {"name": "calculate"}}])
    assert r.text == "hi" and r.tool_calls[0].name == "calculate" and r.usage.total == 18
    sent = chat.seen
    assert sent[0] == {"role": "system", "content": "SYS"} and sent[2]["tool_calls"][0]["type"] == "tool_call"
    assert sent[3]["tool_call_id"] == "a" and chat.bound
    assert extract_text([{"type": "text", "text": "a"}, {"type": "x"}, {"type": "text", "text": "b"}]) == "ab"


def test_adapter_classifies_errors():
    class RateLimitError(Exception):
        status_code = 429

    class Boom(Exception):
        pass

    for exc, transient in [(RateLimitError("slow down"), True), (Boom("invalid api key"), False),
                           (TimeoutError("request timed out"), True)]:
        c = LangChainClient("fake", "m", FakeChat(exc=exc))
        try:
            c.generate("s", [{"role": "user", "content": "q"}], [])
        except LLMError as e:
            assert e.transient is transient, (exc, e.transient)
        else:
            raise AssertionError("no error")
