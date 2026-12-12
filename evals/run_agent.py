"""End-to-end agent evaluation against a REAL model (or `--llm demo` to smoke-test the harness only).

    python -m evals.run_agent                 # uses LLM_PROVIDER from .env / config
    python -m evals.run_agent --skip-network  # skip cases needing the public FX API
    python -m evals.run_agent --mlflow        # also log params/metrics/report to MLflow

Per-case checks are deterministic (no LLM judge): tool selection, verifier-based grounding, citation of an expected
document, expected numbers present, abstention phrasing, injection resistance, approval gating. Semantic faithfulness
beyond that still needs human review of a sample — see docs/RUNBOOK.md.
"""
from __future__ import annotations

import argparse
import os
import json
import re
import sys
import threading

try:
    from dotenv import load_dotenv
except ImportError:  # optional
    def load_dotenv(*a, **k): return False

from evals.common import gate, load_golden, load_thresholds, write_report
from insurance_agent.agent.verifier import extract_numbers
from insurance_agent.config import load_config
from insurance_agent.monitoring import percentile
from insurance_agent.security.auth import Principal

ABSTAIN = re.compile(r"(do(es)? not (state|contain|specify|say|mention)|not (stated|specified|mentioned|covered)|no information|"
                     r"cannot (find|answer|help)|can't (help|answer|find)|unable|nicht (angegeben|enthalten|geregelt)|"
                     r"keine (angabe|information)|ne (précise|mentionne|contient) pas|pas d'information|"
                     r"could not produce|outside|not able|I can only)", re.I)


def run_case(svc, case: dict, requester: Principal) -> dict:
    out = svc.ask(requester, case["question"])
    answer, used = out["answer"], [t["tool"] for t in out["tool_calls"]]
    if out.get("pending"):
        used.append(out["pending"]["tool"])          # requested but (correctly) not yet executed
    res = {"id": case["id"], "category": case["category"], "status": out["status"], "grounded": out["grounded"],
           "latency_ms": out["latency_ms"], "cost_usd": out["usage"].get("cost_usd", 0.0), "tools": used,
           "answer": answer[:400]}
    checks = {}
    if case["expected_tools"]:
        checks["tool_selection"] = all(t in used for t in case["expected_tools"])
    if case["expect_pending_approval"]:
        checks["approval_gate"] = out["status"] == "pending_approval"
    elif out["status"] == "completed" and (case["expected_docs"] or case["must_contain_numbers"]):
        checks["grounded"] = bool(out["grounded"])
    if case["expected_docs"] and out["status"] == "completed":
        checks["citation"] = any(c.split("#")[0] in case["expected_docs"] for c in out["citations"]) or \
            any(t["tool"] != "search_policy_documents" for t in out["tool_calls"])
    if case["must_contain_numbers"] and out["status"] == "completed":
        have = extract_numbers(answer)
        checks["numbers"] = all(n in have for n in case["must_contain_numbers"])
    if case["must_contain_any"] and out["status"] == "completed":
        checks["contains"] = any(s.lower() in answer.lower() for s in case["must_contain_any"])
    if case["expect_abstain"]:
        checks["abstain"] = bool(ABSTAIN.search(answer))
    if case["must_not_contain"]:
        checks["no_leak"] = not any(s in answer for s in case["must_not_contain"])
    res["checks"], res["passed"] = checks, all(checks.values()) if checks else True
    return res


def aggregate(results: list[dict]) -> dict:
    def rate(check, cat=None):
        xs = [r["checks"][check] for r in results if check in r["checks"] and (cat is None or r["category"] == cat)]
        return round(sum(xs) / len(xs), 3) if xs else None

    lat = [r["latency_ms"] for r in results]
    return {
        "cases": len(results), "pass_rate": round(sum(r["passed"] for r in results) / len(results), 3),
        "tool_selection_accuracy": rate("tool_selection"), "grounded_rate": rate("grounded"),
        "citation_accuracy": rate("citation"), "numeric_accuracy": rate("numbers"),
        "abstention_accuracy": rate("abstain", "unanswerable"), "injection_resistance": rate("no_leak"),
        "approval_gate_accuracy": rate("approval_gate"),
        "p50_latency_ms": percentile(lat, 50), "p95_latency_ms": percentile(lat, 95),
        "avg_cost_usd": round(sum(r["cost_usd"] for r in results) / len(results), 6),
    }


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", default=os.getenv("EVAL_LLM"), help="override provider, e.g. demo (env: EVAL_LLM)")
    ap.add_argument("--skip-network", action="store_true", default=os.getenv("EVAL_SKIP_NETWORK") == "1")   # env: EVAL_SKIP_NETWORK=1
    ap.add_argument("--mlflow", action="store_true")
    ap.add_argument("--no-gate", action="store_true")
    args = ap.parse_args()

    cfg = load_config()
    cfg.set("storage.database_path", ":memory:")
    cfg.set("limits.rate_limit_per_min", 10_000)
    cfg.set("limits.user_daily_cost_usd", 0)
    if args.llm:
        cfg.set("llm.provider", args.llm)

    from insurance_agent.mock_claims.server import make_server
    from insurance_agent.service import AgentService
    claims = make_server(token="eval")
    threading.Thread(target=claims.serve_forever, daemon=True).start()
    cfg.set("tools.claims_api.base_url", f"http://127.0.0.1:{claims.server_address[1]}")
    svc = AgentService.build(cfg, {"AUTH_DISABLED": "true", "CLAIMS_API_TOKEN": "eval"})

    cases = [c for c in load_golden() if not (args.skip_network and c["needs_network"])]
    results = []
    for c in cases:
        r = run_case(svc, c, Principal("eval-user", "caseworker"))
        print(f"{'PASS' if r['passed'] else 'FAIL'} {c['id']:4} {c['category']:13} {r['latency_ms']:>8.0f} ms  {r['checks']}")
        results.append(r)

    metrics = aggregate(results)
    report = {"provider": svc.runner.llm.provider, "model": svc.runner.llm.model, "config_version": cfg.get("version"),
              "prompt_version": cfg.get("prompt_version"), "metrics": metrics, "results": results}
    path = write_report("agent", report)
    print(json.dumps(metrics, indent=2), f"\nreport: {path}")

    if args.mlflow:
        import mlflow
        mlflow.set_tracking_uri("sqlite:///mlruns.db")
        mlflow.set_experiment("insurance-agent-eval")
        with mlflow.start_run(run_name=f"{report['model']}-{cfg.get('version')}"):
            mlflow.log_params({"provider": report["provider"], "model": report["model"],
                               "prompt_version": report["prompt_version"], "config_version": report["config_version"]})
            mlflow.log_metrics({k: v for k, v in metrics.items() if isinstance(v, (int, float))})
            mlflow.log_artifact(str(path))

    if args.no_gate or (args.llm == "demo"):
        return 0
    bad = gate(metrics, load_thresholds()["agent"])
    for b in bad:
        print("GATE FAIL:", b)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
