from insurance_agent.observability.tracing import Tracer
from insurance_agent.tools.base import ToolError
from insurance_agent.tools.http_client import CircuitBreaker, HttpClient
from tests.helpers import claims_server, raises


def client(srv, **kw):
    return HttpClient(f"http://127.0.0.1:{srv.server_address[1]}", ["127.0.0.1"], Tracer(), sleep=lambda s: None,
                      default_headers={"Authorization": "Bearer tok"}, **kw)


def test_get_json_ok_and_404_is_not_retried():
    srv = claims_server()
    c = client(srv)
    assert c.get_json("/claims/CLM-2026-0001")["status"] == "paid"
    with raises(ToolError, "404"):
        c.get_json("/claims/CLM-2026-9999")


def test_retries_transient_503_then_succeeds():
    srv = claims_server()
    srv.fail_next = 2
    assert client(srv, max_retries=2).get_json("/claims/CLM-2026-0001")["claim_id"] == "CLM-2026-0001"


def test_gives_up_after_retries_and_reports_attempts():
    srv = claims_server()
    srv.fail_next = 10
    with raises(ToolError, "3 attempt"):
        client(srv, max_retries=2).get_json("/claims/CLM-2026-0001")
    srv.fail_next = 0


def test_circuit_breaker_opens_and_recovers():
    now = [0.0]
    br = CircuitBreaker(failure_threshold=2, cooldown_s=10, clock=lambda: now[0])
    br.record(False); br.record(False)
    assert not br.allow()
    now[0] = 11.0
    assert br.allow()
    br.record(True)
    assert br.allow()


def test_open_breaker_short_circuits_requests():
    srv = claims_server()
    br = CircuitBreaker(failure_threshold=1, cooldown_s=999)
    br.record(False)
    with raises(ToolError, "circuit open"):
        client(srv, breaker=br).get_json("/claims/CLM-2026-0001")


def test_host_allowlist_blocks_ssrf():
    srv = claims_server()
    c = HttpClient(f"http://127.0.0.1:{srv.server_address[1]}", ["example.com"], Tracer())
    with raises(ToolError, "allow-list"):
        c.get_json("/claims/CLM-2026-0001")
    c2 = client(srv)
    with raises(ToolError, "allow-list"):
        c2.get_json("http://169.254.169.254/latest/meta-data")


def test_post_is_idempotent_with_key():
    srv = claims_server()
    c = client(srv)
    a = c.post_json("/claims/CLM-2026-0001/escalate", {"reason": "r"}, headers={"Idempotency-Key": "k-test-1"}, retry=True)
    b = c.post_json("/claims/CLM-2026-0001/escalate", {"reason": "r"}, headers={"Idempotency-Key": "k-test-1"}, retry=True)
    assert a["ticket_id"] == b["ticket_id"] and b.get("replayed") is True
    with raises(ToolError, "400"):
        c.post_json("/claims/CLM-2026-0001/escalate", {"reason": "r"})


def test_bad_token_is_401():
    srv = claims_server()
    c = HttpClient(f"http://127.0.0.1:{srv.server_address[1]}", ["127.0.0.1"], Tracer(),
                   default_headers={"Authorization": "Bearer wrong"})
    with raises(ToolError, "401"):
        c.get_json("/claims/CLM-2026-0001")
