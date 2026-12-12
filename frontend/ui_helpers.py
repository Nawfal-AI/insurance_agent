"""Pure helpers for the Streamlit UI (no streamlit import, so they can be unit-tested)."""
from __future__ import annotations

import json
import re
from datetime import datetime

MAX_HISTORY_TURNS = 20      # backend accepts at most 50
MAX_TURN_CHARS = 4000       # backend limit per turn


def build_history(messages: list[dict]) -> list[dict]:
    """History to send to the backend: raw question/answer text only (no UI decorations, no errors,
    no unfinished approval placeholders), most recent turns last."""
    turns = []
    for m in messages:
        text = (m.get("raw") or "").strip()
        if not text or m.get("error") or m.get("pending"):
            continue
        turns.append({"role": m["role"], "content": text[:MAX_TURN_CHARS]})
    return turns[-MAX_HISTORY_TURNS:]


_CITE = re.compile(r"\[([A-Za-z0-9_.\-]+#\d+)\]")
_CLAUSE_LINE = re.compile(r"^\[([A-Za-z0-9_.\-]+#\d+)\] (.+?)(?: \(relevance [0-9.]+\))?$", re.M)


def clause_titles(data: dict) -> dict[str, str]:
    """Map clause id -> human title, read from the search tool observations of this run."""
    titles: dict[str, str] = {}
    for tc in data.get("tool_calls") or []:
        for cid, title in _CLAUSE_LINE.findall(tc.get("observation") or ""):
            titles.setdefault(cid, title.strip())
    return titles


def footnotes(answer: str, data: dict) -> str:
    """Replace inline clause ids like [policy_004_premium_terms#0] with numbered footnotes [1] and list the
    sources with their titles. The stored/raw answer is unchanged (the verifier needs the ids)."""
    order: list[str] = []
    for cid in _CITE.findall(answer):
        if cid not in order:
            order.append(cid)
    if not order:
        return answer
    body = _CITE.sub(lambda m: f"[{order.index(m.group(1)) + 1}]", answer)
    titles = clause_titles(data)
    lines = [f"[{i}] {titles.get(cid, 'Policy clause')} (`{cid}`)" for i, cid in enumerate(order, 1)]
    return body + "\n\n**Sources**\n\n" + "\n\n".join(lines)


def decorate(data: dict) -> str:
    """Answer text as shown to the user, with sources / warnings / approval state."""
    status = data.get("status")
    if status == "pending_approval":
        tool = (data.get("pending") or {}).get("tool", "action")
        return (f"⏳ **Waiting for supervisor approval**: `{tool}` has not been performed yet. "
                f"Reference: `{data.get('run_id')}`")
    answer = data.get("answer") or ""
    if status == "failed" and not answer:
        answer = "The request could not be completed."
    if data.get("grounded") is False:
        answer += "\n\n⚠️ *This answer could not be verified against the policy documents.*"
    elif _CITE.search(answer):
        answer = footnotes(answer, data)
    elif data.get("citations"):
        answer += "\n\n*Sources:* " + ", ".join(f"`{c}`" for c in data["citations"])
    return answer


def message_from_response(data: dict) -> dict:
    return {"role": "assistant", "raw": data.get("answer") or "", "data": data,
            "pending": data.get("status") == "pending_approval", "run_id": data.get("run_id")}


def error_message(text: str) -> dict:
    return {"role": "assistant", "raw": "", "error": True, "text": f"⚠️ {text}", "data": {}}


def display_text(m: dict) -> str:
    if m["role"] == "user":
        return m["raw"]
    if m.get("error"):
        return m["text"]
    return decorate(m.get("data", {}))


def annotate_pending(pending: list[dict]) -> list[dict]:
    """Readable view of the supervisor's approval queue, oldest first. Requests with the same user, tool and
    arguments as an earlier one are flagged as duplicates (the first one is the original)."""
    items, seen = [], {}
    for p in sorted(pending, key=lambda x: x.get("requested_at") or 0):
        action = p.get("action") or {}
        tool, args = action.get("tool", "action"), action.get("args") or {}
        sig = (p.get("requested_by"), tool, json.dumps(args, sort_keys=True))
        run_id = p.get("run_id", "")
        if tool == "escalate_claim":
            title = f"Escalate claim {args.get('claim_id', '?')}"
            details = [("Reason", args.get("reason", ""))]
        else:
            title = tool
            details = [(k, str(v)) for k, v in args.items()]
        ts = p.get("requested_at")
        when = datetime.fromtimestamp(ts).strftime("%d %b %Y, %H:%M:%S") if ts else "unknown time"
        items.append({"run_id": run_id, "title": title, "requested_by": p.get("requested_by", "?"), "when": when,
                      "details": details, "duplicate_of": seen.get(sig), "raw": p})
        seen.setdefault(sig, run_id)
    return items
