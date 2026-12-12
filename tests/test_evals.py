from evals.common import gate, load_golden, load_thresholds
from evals.run_agent import aggregate, run_case
from evals.run_retrieval import evaluate
from insurance_agent.config import load_config
from insurance_agent.llm.scripted import call, text
from insurance_agent.rag.chunking import load_documents
from tests.helpers import ALICE, Env, retriever


def test_golden_dataset_is_well_formed_and_references_real_documents():
    cases = load_golden()
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)) and len(cases) >= 30
    docs = {d.doc_id for d in load_documents(load_config().resolve_path("retrieval.corpus_dir"))}
    for c in cases:
        assert set(c["expected_docs"]) <= docs, c["id"]
        assert c["question"].strip() and c["category"]
    assert {"retrieval", "multilingual", "calculation", "structured", "approval", "unanswerable", "injection"} <= \
        {c["category"] for c in cases}


def test_retrieval_quality_gate_passes_on_ci_baseline():
    m = evaluate(retriever(), load_golden())
    assert gate(m, load_thresholds()["retrieval_hashing_baseline"]) == [], m


def test_gate_reports_violations():
    assert gate({"a": 0.5, "b": 10}, {"a": {"min": 0.9}, "b": {"max": 5}, "c": {"min": 1}}) == \
        ["a=0.5 < min 0.9", "b=10 > max 5", "c: no value"]


def test_agent_eval_harness_scores_cases_with_scripted_llm():
    case = next(c for c in load_golden() if c["id"] == "r01")
    env = Env([call("search_policy_documents", {"query": "deadline to file a claim within days"}),
               text("Claims must be filed within 30 days [policy_003_claim_process#0].")])
    res = run_case(env.service, case, ALICE)
    assert res["passed"] and res["checks"]["numbers"] and res["checks"]["citation"] and res["checks"]["grounded"]
    case_u = next(c for c in load_golden() if c["id"] == "u01")
    env2 = Env([text("The policy documents do not state anything about dental treatment.")])
    assert run_case(env2.service, case_u, ALICE)["checks"]["abstain"]
    agg = aggregate([res])
    assert agg["grounded_rate"] == 1.0 and agg["cases"] == 1
