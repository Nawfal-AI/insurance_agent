"""Concrete tools. Each one is a small, typed, individually-testable function."""
from __future__ import annotations

import ast
import json
import operator
import uuid
from decimal import Decimal, DivisionByZero, InvalidOperation
from pathlib import Path

from insurance_agent.tools.base import ToolError, ToolResult, ToolSpec
from insurance_agent.tools.http_client import HttpClient

NO_RESULTS = "NO_RELEVANT_CLAUSES: nothing in the policy documents matches this query."

# ---------------------------------------------------------------- calculator --
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_UN = {ast.UAdd: operator.pos, ast.USub: operator.neg}
MAX_EXPR_CHARS, MAX_NODES, MAX_ABS = 200, 60, Decimal("1e15")


def safe_eval(expression: str) -> Decimal:
    """Arithmetic only (+ - * / // % and parentheses) on Decimals. No exponentiation, names or calls, so
    cost is bounded — the previous eval()+regex version accepted `9**9**9` (CPU/memory DoS)."""
    if len(expression) > MAX_EXPR_CHARS:
        raise ToolError("expression too long", "invalid_args")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError:
        raise ToolError("not a valid arithmetic expression", "invalid_args") from None
    if sum(1 for _ in ast.walk(tree)) > MAX_NODES:
        raise ToolError("expression too complex", "invalid_args")

    def ev(node) -> Decimal:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            val = Decimal(str(node.value))
            if not val.is_finite() or abs(val) > MAX_ABS:
                raise ToolError("number out of range", "invalid_args")
            return val
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
            val = _BIN[type(node.op)](ev(node.left), ev(node.right))
        elif isinstance(node, ast.UnaryOp) and type(node.op) in _UN:
            val = _UN[type(node.op)](ev(node.operand))
        else:
            raise ToolError("only numbers and + - * / // % ( ) are allowed", "invalid_args")
        if abs(val) > MAX_ABS:
            raise ToolError("result out of range", "invalid_args")
        return val

    try:
        return ev(tree)
    except (DivisionByZero, InvalidOperation, ZeroDivisionError):
        raise ToolError("division by zero", "invalid_args") from None


def fmt_decimal(d: Decimal) -> str:
    d = d.quantize(Decimal("0.01")) if d != d.to_integral() else d.to_integral()
    return format(d.normalize() if d == d.to_integral() else d, "f")


def calculate_tool() -> ToolSpec:
    return ToolSpec(
        "calculate",
        "Evaluate arithmetic for claim amounts, e.g. '1200 - 500'. Supports + - * / // % and parentheses only. "
        "Every number must come from the user or from a retrieved clause.",
        {"type": "object", "properties": {"expression": {"type": "string", "maxLength": MAX_EXPR_CHARS}},
         "required": ["expression"]},
        lambda expression: fmt_decimal(safe_eval(expression)),
    )


# ------------------------------------------------------------------ glossary --
def glossary_tool(path: Path) -> ToolSpec:
    data = json.loads(Path(path).read_text(encoding="utf-8"))

    def lookup(term: str, language: str = "en") -> str:
        entry = data.get(term.strip().lower())
        if not entry:
            raise ToolError(f"'{term}' is not in the glossary. Known terms: {', '.join(sorted(data))}", "tool_error")
        return entry.get(language) or entry["en"]

    return ToolSpec(
        "lookup_term", "Look up the definition of an insurance term (deductible, exclusion, arbitration, premium).",
        {"type": "object", "properties": {"term": {"type": "string", "maxLength": 60},
                                          "language": {"type": "string", "enum": ["en", "de", "fr"]}},
         "required": ["term"]},
        lookup,
    )


# ----------------------------------------------------------------------- RAG --
def search_tool(retriever, default_k: int = 4) -> ToolSpec:
    def search(query: str, k: int | None = None) -> ToolResult:
        hits = retriever.search(query, k=k or default_k)
        if not hits:
            return ToolResult(NO_RESULTS, {"empty": True, "chunks": {}})
        blocks, chunks = [], {}
        for h in hits:
            blocks.append(f"[{h.chunk.chunk_id}] {h.chunk.title} (relevance {h.dense:.2f})\n{h.chunk.text}")
            chunks[h.chunk.chunk_id] = h.chunk.text
        return ToolResult("\n\n".join(blocks), {"chunks": chunks, "empty": False})

    return ToolSpec(
        "search_policy_documents",
        "Search the policy documents (German, French or English) for clauses relevant to a question. Returns clause "
        "text with ids like [policy_003_claim_process#0]; cite those ids in your answer.",
        {"type": "object", "properties": {"query": {"type": "string", "maxLength": 500},
                                          "k": {"type": "integer", "minimum": 1, "maximum": 8}},
         "required": ["query"]},
        search,
    )


# ------------------------------------------------------------- real APIs ------
_CLAIM_ID = r"CLM-\d{4}-\d{4}"


def claim_status_tool(client: HttpClient) -> ToolSpec:
    def handler(claim_id: str) -> str:
        data = client.get_json(f"/claims/{claim_id}")
        return json.dumps(data, sort_keys=True)

    return ToolSpec(
        "get_claim_status", "Fetch the current status of a claim from the claims system (read-only).",
        {"type": "object", "properties": {"claim_id": {"type": "string", "pattern": _CLAIM_ID}},
         "required": ["claim_id"]},
        handler,
    )


def escalate_claim_tool(client: HttpClient) -> ToolSpec:
    def handler(claim_id: str, reason: str) -> str:
        # Idempotency key makes a (human-approved) write safe to retry end-to-end.
        key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"escalate:{claim_id}:{reason}"))
        data = client.post_json(f"/claims/{claim_id}/escalate", {"reason": reason},
                                headers={"Idempotency-Key": key}, retry=True)
        return json.dumps(data, sort_keys=True)

    return ToolSpec(
        "escalate_claim",
        "Escalate a claim to a senior reviewer in the claims system. This WRITES data and needs supervisor approval; "
        "call it only when the user explicitly asks for an escalation.",
        {"type": "object", "properties": {"claim_id": {"type": "string", "pattern": _CLAIM_ID},
                                          "reason": {"type": "string", "maxLength": 500}},
         "required": ["claim_id", "reason"]},
        handler, writes=True, requires_approval=True,
    )


def convert_currency_tool(client: HttpClient) -> ToolSpec:
    def handler(amount: float, from_currency: str, to_currency: str) -> str:
        if from_currency == to_currency:
            return f"{amount} {from_currency} = {amount} {to_currency} (same currency)"
        data = client.get_json("/latest", params={"base": from_currency, "symbols": to_currency})
        try:
            rate = Decimal(str(data["rates"][to_currency]))
            date = data["date"]
        except (KeyError, InvalidOperation, TypeError):
            raise ToolError("unexpected response from the exchange-rate service", "upstream_error") from None
        converted = (Decimal(str(amount)) * rate).quantize(Decimal("0.01"))
        return (f"{amount} {from_currency} = {converted} {to_currency} "
                f"(rate {rate}, ECB reference rate of {date}, via frankfurter.dev)")

    iso = {"type": "string", "pattern": r"[A-Z]{3}"}
    return ToolSpec(
        "convert_currency", "Convert an amount between currencies at the latest ECB reference rate (public API). "
                            "Use for foreign-currency invoices before applying CHF limits.",
        {"type": "object", "properties": {"amount": {"type": "number", "minimum": 0, "maximum": 1e9},
                                          "from_currency": iso, "to_currency": iso},
         "required": ["amount", "from_currency", "to_currency"]},
        handler,
    )


def build_registry(cfg, retriever, tracer, *, claims_token: str = "", glossary_path: Path | None = None):
    from insurance_agent.tools.base import ToolRegistry
    from insurance_agent.tools.http_client import CircuitBreaker
    hosts = cfg.get("tools.allowed_hosts", [])
    brk = cfg.get("tools.breaker", {})
    claims = HttpClient(cfg.get("tools.claims_api.base_url"), hosts, tracer,
                        timeout_s=cfg.get("tools.claims_api.timeout_s", 5),
                        breaker=CircuitBreaker(brk.get("failure_threshold", 5), brk.get("cooldown_s", 30)),
                        default_headers={"Authorization": f"Bearer {claims_token}"} if claims_token else {})
    fx = HttpClient(cfg.get("tools.fx_api.base_url"), hosts, tracer, timeout_s=cfg.get("tools.fx_api.timeout_s", 5),
                    breaker=CircuitBreaker(brk.get("failure_threshold", 5), brk.get("cooldown_s", 30)))
    approval = set(cfg.get("tools.approval_required", []))
    tools = [
        search_tool(retriever, cfg.get("retrieval.top_k", 4)),
        calculate_tool(),
        glossary_tool(glossary_path or cfg.resolve_path("retrieval.corpus_dir").parent / "structured" / "glossary.json"),
        claim_status_tool(claims),
        escalate_claim_tool(claims),
        convert_currency_tool(fx),
    ]
    for t in tools:
        t.timeout_s = cfg.get("limits.tool_timeout_s", 10)
        if t.name in approval:
            t.requires_approval = True
    return ToolRegistry(tools)
