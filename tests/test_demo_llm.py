"""The rule-based demo model: small talk gets a greeting, real questions still go through retrieval."""
from tests.helpers import Env
from insurance_agent.llm.scripted import ExtractiveDemoLLM


def _env():
    env = Env([])
    env.runner.llm = ExtractiveDemoLLM()
    return env


def test_small_talk_gets_greeting_without_tools():
    for q in ("hi", "how are you?", "Hello!", "Danke"):
        r = _env().run(q)
        assert r.status == "completed", q
        assert not r.tool_calls, q
        assert "policy documents" in r.answer, q


def test_policy_question_still_uses_retrieval():
    r = _env().run("What is the standard deductible?")
    assert r.status == "completed"
    assert [t["tool"] for t in r.tool_calls] == ["search_policy_documents"]
    assert "[policy_" in r.answer


def test_demo_answer_picks_the_relevant_sentence_only():
    r = _env().run("What is the standard deductible?")
    assert "deductible is CHF 500" in r.answer
    assert "premium is CHF 1,200" not in r.answer


def test_claim_status_is_human_readable():
    from insurance_agent.llm.scripted import describe_claim
    text = describe_claim({"claim_id": "CLM-2026-0003", "status": "in_review", "amount_chf": 800.5})
    assert text == "Claim CLM-2026-0003 is currently in review, with a claimed amount of CHF 800.50."
    assert "CHF 15,000.00" in describe_claim({"claim_id": "X", "status": "approved", "amount_chf": 15000.0})


def test_demo_finds_right_clause_even_when_not_ranked_first():
    r = _env().run("What is the deadline to file a claim?")
    assert "within 30 days" in r.answer and "policy_003_claim_process#0" in r.answer
    assert "deductible" not in r.answer


def test_demo_abstains_on_weak_overlap():
    # one shared word ("claim") out of two question terms must not produce an unrelated clause
    r = _env().run("are there any claim for approval?")
    assert r.answer == "The policy documents do not state this."
    assert not r.citations
