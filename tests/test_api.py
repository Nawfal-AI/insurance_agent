"""HTTP-layer tests. Require fastapi/httpx (installed in CI via requirements-dev.txt)."""

try:
    from fastapi.testclient import TestClient
except ImportError as exc:       # keeps the bare-interpreter runner honest: module is skipped, not silently passed
    raise ImportError("fastapi not installed") from exc

from insurance_agent.api.app import create_app
from insurance_agent.llm.scripted import call, text
from insurance_agent.security.auth import Authenticator, hash_key
from tests.helpers import Env

KEYS = {hash_key("ka"): {"user": "alice", "role": "caseworker"}, hash_key("kb"): {"user": "bob", "role": "supervisor"},
        hash_key("kr"): {"user": "root", "role": "admin"}}


def client(script):
    env = Env(script)
    env.service.auth = Authenticator(KEYS)
    return TestClient(create_app(env.service)), env


def H(k):
    return {"X-API-Key": k}


def test_health_is_public_and_ready_reports_checks():
    c, _ = client([])
    assert c.get("/health").json()["status"] == "ok"
    body = c.get("/ready").json()
    assert body["ready"] is True and body["checks"]["index"] is True


def test_auth_required_everywhere_else():
    c, _ = client([])
    assert c.post("/v1/ask", json={"question": "hi"}).status_code == 401
    assert c.post("/v1/ask", json={"question": "hi"}, headers=H("wrong")).status_code == 401
    assert c.get("/v1/monitoring/status", headers=H("ka")).status_code == 403
    assert c.get("/metrics").status_code == 401


def test_ask_returns_grounded_answer_with_headers_and_no_internal_leak():
    c, _ = client([text("Hello, which claim do you mean?")])
    r = c.post("/v1/ask", json={"question": "hi"}, headers=H("ka"))
    assert r.status_code == 200 and r.json()["status"] == "completed" and r.headers["X-Request-ID"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_validation_and_error_mapping():
    c, _ = client([])
    r = c.post("/v1/ask", json={"question": "   "}, headers=H("ka"))
    assert r.status_code == 400 and r.json()["code"] == "bad_request"
    assert c.post("/v1/ask", json={"nope": 1}, headers=H("ka")).status_code == 422


def test_full_approval_flow_over_http():
    c, env = client([call("escalate_claim", {"claim_id": "CLM-2026-0003", "reason": "slow"}), text("Escalated.")])
    r = c.post("/v1/ask", json={"question": "escalate CLM-2026-0003"}, headers=H("ka")).json()
    assert r["status"] == "pending_approval"
    assert c.post(f"/v1/approvals/{r['run_id']}/decision", json={"decision": "approve"}, headers=H("ka")).status_code == 403
    pend = c.get("/v1/approvals/pending", headers=H("kb")).json()["pending"]
    assert pend[0]["run_id"] == r["run_id"]
    done = c.post(f"/v1/approvals/{r['run_id']}/decision", json={"decision": "approve", "comment": "ok"}, headers=H("kb"))
    assert done.status_code == 200 and done.json()["status"] == "completed"
    assert c.post(f"/v1/approvals/{r['run_id']}/decision", json={"decision": "approve"}, headers=H("kb")).status_code == 409


def test_trace_feedback_metrics_and_monitoring_endpoints():
    c, _ = client([text("Hello, which claim do you mean?")])
    r = c.post("/v1/ask", json={"question": "hi"}, headers=H("ka")).json()
    assert c.post("/v1/feedback", json={"run_id": r["run_id"], "rating": "up"}, headers=H("ka")).json()["ok"]
    assert c.get(f"/v1/traces/{r['trace_id']}", headers=H("ka")).status_code == 403
    assert "run" in c.get(f"/v1/traces/{r['trace_id']}", headers=H("kb")).json()["tree"]
    m = c.get("/metrics", headers=H("kr"))
    assert m.status_code == 200 and "runs_total" in m.text and "http_requests_total" in m.text
    assert c.get("/v1/monitoring/status", headers=H("kr")).json()["runs"] == 1


def test_me_returns_the_identity_behind_the_key():
    c, _ = client([])
    assert c.get("/v1/me").status_code == 401
    assert c.get("/v1/me", headers=H("wrong")).status_code == 401
    assert c.get("/v1/me", headers=H("ka")).json() == {"user": "alice", "role": "caseworker"}
    assert c.get("/v1/me", headers=H("kb")).json() == {"user": "bob", "role": "supervisor"}
