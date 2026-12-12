from insurance_agent.tools.base import ToolError, ToolRegistry, ToolSpec, validate_args
from insurance_agent.tools.builtin import calculate_tool, convert_currency_tool, fmt_decimal, safe_eval
from insurance_agent.tools.http_client import HttpClient
from insurance_agent.observability.tracing import Tracer
from tests.helpers import fx_server, raises


def ev(e):
    return fmt_decimal(safe_eval(e))


def test_calculator_arithmetic():
    assert ev("1200 - 500") == "700"
    assert ev("(500+500)*2") == "2000"
    assert ev("10/4") == "2.50"
    assert ev("1200.50 - 500") == "700.50"
    assert ev("-5 + 3") == "-2"


def test_calculator_rejects_dangerous_or_unbounded_input():
    for bad in ["9**9**9", "__import__('os').system('id')", "abs(3)", "a+1", "1e400", "1/0",
                "99999999999999*99999999999999", "1+" * 100 + "1", "x" * 300]:
        with raises(ToolError):
            safe_eval(bad)


def test_calculator_tool_wrapper():
    assert calculate_tool().handler("1200 - 500") == "700"


def test_validate_args_required_extra_enum_pattern_and_coercion():
    schema = {"type": "object", "properties": {
        "claim_id": {"type": "string", "pattern": r"CLM-\d{4}-\d{4}"},
        "n": {"type": "integer", "minimum": 1, "maximum": 8},
        "lang": {"type": "string", "enum": ["en", "de"]}}, "required": ["claim_id"]}
    assert validate_args(schema, {"claim_id": "CLM-2026-0001", "n": "3"}) == {"claim_id": "CLM-2026-0001", "n": 3}
    with raises(ToolError, "missing required"):
        validate_args(schema, {})
    with raises(ToolError, "invalid format"):
        validate_args(schema, {"claim_id": "bad"})
    with raises(ToolError, "unexpected"):
        validate_args(schema, {"claim_id": "CLM-2026-0001", "evil": 1})
    with raises(ToolError, "<="):
        validate_args(schema, {"claim_id": "CLM-2026-0001", "n": 99})
    with raises(ToolError, "one of"):
        validate_args(schema, {"claim_id": "CLM-2026-0001", "lang": "xx"})
    with raises(ToolError):
        validate_args(schema, {"claim_id": "CLM-2026-0001", "n": True})


def test_registry_is_least_privilege():
    t_all = ToolSpec("a", "d", {"type": "object", "properties": {}}, lambda: "x")
    t_sup = ToolSpec("b", "d", {"type": "object", "properties": {}}, lambda: "x", allowed_roles=frozenset({"supervisor"}))
    reg = ToolRegistry([t_all, t_sup])
    assert [s["function"]["name"] for s in reg.schemas_for("caseworker")] == ["a"]
    assert sorted(s["function"]["name"] for s in reg.schemas_for("supervisor")) == ["a", "b"]
    with raises(ValueError):
        reg.register(t_all)


def test_currency_conversion_against_http_api_shape():
    srv = fx_server(rate="0.93", date="2026-12-09")
    client = HttpClient(f"http://127.0.0.1:{srv.server_address[1]}/v1", ["127.0.0.1"], Tracer())
    out = convert_currency_tool(client).handler(100, "EUR", "CHF")
    assert "93.00 CHF" in out and "2026-12-09" in out
    assert "same currency" in convert_currency_tool(client).handler(5, "CHF", "CHF")
    srv.shutdown()
