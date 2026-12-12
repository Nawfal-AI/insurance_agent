import json

from insurance_agent.agent.formatting import describe_object, humanize_json_in_text
from insurance_agent.llm.scripted import ExtractiveDemoLLM
from tests.helpers import Env

ESC = {"claim_id": "CLM-2026-0003", "reason": "the review is taking too long.", "status": "escalated",
       "ticket_id": "ESC-78DE3867"}


def test_escalation_json_becomes_a_sentence():
    text = humanize_json_in_text("Escalation result: " + json.dumps(ESC))
    assert "{" not in text and '"' not in text.replace('"the review is taking too long."', "")
    assert "ESC-78DE3867" in text and "CLM-2026-0003" in text


def test_claim_json_becomes_a_sentence():
    d = {"claim_id": "CLM-2026-0003", "coverage": "liability", "status": "in_review", "amount_chf": 800.5}
    assert humanize_json_in_text(json.dumps(d)) == \
        "Claim CLM-2026-0003 (liability) is currently in review, with a claimed amount of CHF 800.50."


def test_unknown_object_becomes_a_short_list_and_fences_are_removed():
    text = humanize_json_in_text('Result:\n```json\n{"rate": 0.93, "pair": "EUR/CHF", "ok": true}\n```')
    assert "```" not in text and "{" not in text
    assert "Rate: 0.93" in text and "Ok: yes" in text


def test_plain_text_citations_and_braces_are_untouched():
    for t in ("The deductible is CHF 500 [policy_004#0].", "Section [1] applies.", "Use {curly} braces", ""):
        assert humanize_json_in_text(t) == t


def test_nested_and_list_values():
    assert "Items: a, b" in describe_object({"items": ["a", "b"]})


def _escalation_env():
    from tests.helpers import claims_server
    claims_server().escalations.clear()
    env = Env([])
    env.runner.llm = ExtractiveDemoLLM()
    return env


def test_demo_escalation_approved_and_rejected_answers_are_plain_sentences():
    from tests.helpers import ALICE, BOB
    env = _escalation_env()
    q = "Please escalate claim CLM-2026-0003, the review is taking too long."
    r = env.run(q, principal=ALICE)
    assert r.status == "pending_approval"
    done = env.runner.resume(r.run_id, "approve", BOB, "ok")
    assert done.status == "completed" and "{" not in done.answer and '"claim_id"' not in done.answer
    assert "Escalation ticket" in done.answer and "CLM-2026-0003" in done.answer

    r2 = env.run(q, principal=ALICE)
    rej = env.runner.resume(r2.run_id, "reject", BOB, "Not acceptable")
    assert rej.answer == ("The escalation was rejected by a supervisor and was not performed. "
                          "Comment from the supervisor: Not acceptable.")


def test_corpus_header_formats_both_parse(tmp_path):
    from insurance_agent.rag.chunking import load_documents
    (tmp_path / "a.md").write_text("id: a_doc\ntitle: Plain Header\nlang: de\n\nDer Text.\n", encoding="utf-8")
    (tmp_path / "b.md").write_text("---\nid: b_doc\ntitle: Classic\nlang: en\n---\nThe text.\n", encoding="utf-8")
    docs = {d.doc_id: d for d in load_documents(tmp_path)}
    assert docs["a_doc"].title == "Plain Header" and docs["a_doc"].text == "Der Text." and docs["a_doc"].lang == "de"
    assert docs["b_doc"].title == "Classic" and docs["b_doc"].text == "The text."
