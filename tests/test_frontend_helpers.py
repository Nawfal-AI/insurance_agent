import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "frontend"))
from ui_helpers import build_history, decorate, display_text, error_message, message_from_response  # noqa: E402


def test_history_excludes_errors_pending_and_decorations():
    ok = message_from_response({"status": "completed", "answer": "Deductible is CHF 500.", "citations": ["c#0"],
                                "run_id": "r1"})
    pend = message_from_response({"status": "pending_approval", "run_id": "r2", "pending": {"tool": "escalate_claim"}})
    msgs = [{"role": "user", "raw": "q1"}, ok, {"role": "user", "raw": "escalate"}, pend, error_message("boom")]
    hist = build_history(msgs)
    assert hist == [{"role": "user", "content": "q1"},
                    {"role": "assistant", "content": "Deductible is CHF 500."},
                    {"role": "user", "content": "escalate"}]
    assert "Sources" not in hist[1]["content"]


def test_history_is_trimmed_and_truncated():
    msgs = [{"role": "user", "raw": "x" * 9000} for _ in range(40)]
    hist = build_history(msgs)
    assert len(hist) == 20 and all(len(t["content"]) == 4000 for t in hist)


def test_decorate_variants():
    assert "Waiting for supervisor approval" in decorate({"status": "pending_approval", "run_id": "r",
                                                          "pending": {"tool": "escalate_claim"}})
    assert "could not be verified" in decorate({"status": "completed", "answer": "a", "grounded": False})
    assert "`p#0`" in decorate({"status": "completed", "answer": "a", "grounded": True, "citations": ["p#0"]})
    assert display_text(error_message("x")).startswith("⚠️")
    assert display_text({"role": "user", "raw": "hi"}) == "hi"


def test_pending_message_becomes_final_after_refresh_data():
    m = message_from_response({"status": "completed", "answer": "ESC-1 created", "run_id": "r2"})
    assert m["pending"] is False and m["raw"] == "ESC-1 created"


def test_footnotes_replace_inline_ids_and_show_titles():
    obs = "[policy_004_premium_terms#0] Premium and Deductible Terms \u2014 Section 3 (relevance 0.33)\nThe standard deductible is CHF 500."
    data = {"status": "completed", "grounded": True, "citations": ["policy_004_premium_terms#0"],
            "answer": "The standard deductible is CHF 500 per claim. [policy_004_premium_terms#0]",
            "tool_calls": [{"tool": "search_policy_documents", "observation": obs}]}
    text = decorate(data)
    assert "[policy_004_premium_terms#0]" not in text         # inline id replaced; id only in the sources list
    assert text.split("\n\n")[0].endswith("[1]")
    assert "Premium and Deductible Terms" in text and "`policy_004_premium_terms#0`" in text
    assert data["answer"].endswith("[policy_004_premium_terms#0]")   # raw answer untouched


def test_pending_queue_is_readable_and_flags_duplicates():
    from ui_helpers import annotate_pending
    act = {"tool": "escalate_claim", "args": {"claim_id": "CLM-2026-0003", "reason": "too slow"}}
    q = [{"run_id": "bbbb2222", "requested_by": "alice", "requested_at": 200.0, "action": act},
         {"run_id": "aaaa1111", "requested_by": "alice", "requested_at": 100.0, "action": act},
         {"run_id": "cccc3333", "requested_by": "alice", "requested_at": 300.0,
          "action": {"tool": "escalate_claim", "args": {"claim_id": "CLM-2026-0006", "reason": "x"}}}]
    items = annotate_pending(q)
    assert [i["run_id"] for i in items] == ["aaaa1111", "bbbb2222", "cccc3333"]     # oldest first
    assert items[0]["title"] == "Escalate claim CLM-2026-0003" and items[0]["details"] == [("Reason", "too slow")]
    assert items[0]["duplicate_of"] is None and items[1]["duplicate_of"] == "aaaa1111"
    assert items[2]["duplicate_of"] is None                                         # different claim
