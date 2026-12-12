"""Post-hoc answer verification. NOTES.md concluded that prompt rules alone can't police grounding;
this makes it a hard, deterministic gate:

  1. every [chunk_id] citation must be a clause actually retrieved in THIS run;
  2. when clauses were retrieved, the answer must cite at least one;
  3. every number in the answer must appear in retrieved text, tool output, or the user's own messages
     (derived numbers must come from the `calculate` tool);
  4. an answer with no tool evidence at all may only be short and number-free (greetings, clarifying questions).

It cannot judge semantic faithfulness (e.g. a correct number attached to the wrong clause) — that needs
an LLM judge or human review; see evals/ and docs/RUNBOOK.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

CITATION = re.compile(r"\[([A-Za-z0-9_.\-]+#\d+)\]")
_NUM = re.compile(r"\d[\d’'.,]*\d|\d")
_ABSTAIN = re.compile(r"\s*the policy documents do not state", re.I)
_LIST_MARKER = re.compile(r"(?m)^\s*\d+[.)]\s+")


def normalize_number(raw: str) -> str | None:
    s = raw.replace("’", "").replace("'", "")
    if "," in s and "." in s:
        s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"\d{1,3}(,\d{3})+", s) else s.replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    return format(d.normalize(), "f")


def extract_numbers(text: str, strip_citations: bool = True) -> set[str]:
    if strip_citations:
        text = CITATION.sub(" ", text)
    text = _LIST_MARKER.sub("", text)
    out = set()
    for m in _NUM.findall(text):
        n = normalize_number(m)
        if n is not None:
            out.add(n)
    return out


@dataclass
class Verification:
    ok: bool
    issues: list[str] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)
    invalid_citations: list[str] = field(default_factory=list)
    unsupported_numbers: list[str] = field(default_factory=list)

    def message(self) -> str:
        return "; ".join(self.issues)


def verify_answer(answer: str, *, chunks: dict[str, str], evidence_texts: list[str], user_texts: list[str],
                  tools_used: bool, require_citations: bool = True) -> Verification:
    cites = list(dict.fromkeys(CITATION.findall(answer)))
    invalid = [c for c in cites if c not in chunks]
    issues: list[str] = []

    if invalid:
        issues.append(f"cites clause(s) that were not retrieved in this run: {invalid}")
    # A short, number-free "the documents do not state this" is a valid answer even when irrelevant clauses were
    # retrieved: forcing a citation there would turn correct abstentions into verification failures.
    abstains = bool(_ABSTAIN.match(answer)) and len(answer) < 300 and not extract_numbers(answer) and not cites
    if require_citations and chunks and not abstains and not [c for c in cites if c in chunks]:
        issues.append("no citation: cite the supporting clause id(s) in square brackets, e.g. [policy_003_claim_process#0]")

    answer_numbers = extract_numbers(answer)
    if not tools_used and (answer_numbers or len(answer) > 400):
        issues.append("answer contains facts but no tool was called to retrieve evidence")
    support = set()
    for t in [*chunks.values(), *evidence_texts, *user_texts]:
        support |= extract_numbers(t, strip_citations=False)
    unsupported = sorted(n for n in answer_numbers if n not in support)
    if unsupported:
        issues.append(f"numbers not found in any retrieved clause, tool result or user message: {unsupported}")

    return Verification(not issues, issues, cites, invalid, unsupported)
