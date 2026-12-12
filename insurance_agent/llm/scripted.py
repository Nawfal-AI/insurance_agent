"""Deterministic LLM stand-ins.

* ScriptedLLM        — replays a fixed script; used by unit tests to drive the agent loop.
* ExtractiveDemoLLM  — NOT a real model. A rule-based, extractive responder so the whole pipeline
                       (retrieval -> tools -> approvals -> verification -> tracing) runs with no API key
                       (LLM_PROVIDER=demo). It exists for smoke tests and demos; quality evals need a real LLM.
"""
from __future__ import annotations

import json
import re

from insurance_agent.agent.formatting import describe_claim, humanize_json_in_text
from insurance_agent.llm.base import LLMResponse, ToolCallReq, Usage


class ScriptedLLM:
    provider = "scripted"
    model = "scripted"

    def __init__(self, script: list):
        self._script = list(script)
        self.calls: list[dict] = []

    def generate(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        self.calls.append({"system": system, "messages": [dict(m) for m in messages], "tools": tools})
        if not self._script:
            raise AssertionError("ScriptedLLM script exhausted")
        item = self._script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(system, messages, tools)
        return item


def text(answer: str, tokens: tuple[int, int] = (100, 20)) -> LLMResponse:
    return LLMResponse(text=answer, usage=Usage(*tokens), model="scripted")


def call(name: str, args: dict, call_id: str = "c1", tokens: tuple[int, int] = (100, 20)) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCallReq(call_id, name, args)], usage=Usage(*tokens), model="scripted")


_CLAIM = re.compile(r"CLM-\d{4}-\d{4}")
_SMALL_TALK = re.compile(
    r"^\s*(hi|hello|hey|hallo|salut|bonjour|guten (tag|morgen)|good (morning|afternoon|evening)|"
    r"how are you\??|thanks|thank you|danke|merci)\W*$", re.I)
GREETING = ("Hello! I can answer questions about the policy documents (deductibles, claims process, waiting "
            "periods, ...), look up a claim status, or run a reimbursement calculation. What would you like to know?")
_STOP = set("the a an of to is are what whats which who how do does can i my me in on for and or if be it this that "
            "with by at as from there any".split())
_WORD = re.compile(r"[a-zA-ZäöüéèàÄÖÜ]{3,}")


def _stem(w: str) -> str:
    w = w.lower()
    return w[:4] if len(w) > 4 else w


def _terms(text: str) -> set[str]:
    return {_stem(w) for w in _WORD.findall(text) if w.lower() not in _STOP}


def pick_sentences(question: str, chunks: list[tuple[str, str]], limit: int = 2) -> list[tuple[str, str]]:
    """Extractive 'answer' over ALL retrieved chunks: the sentence(s) sharing most (stemmed) words with the
    question, as (sentence, chunk_id). Returns [] (abstain) unless more than half of the question's terms are matched."""
    q = _terms(question)
    scored = []
    for order, (cid, body) in enumerate(chunks):
        for j, sent in enumerate(x for x in re.split(r"(?<=[.!?])\s+", body.strip()) if x):
            scored.append((len(q & _terms(sent)), -order, -j, sent, cid))
    if not scored:
        return []
    best = max(sc[0] for sc in scored)
    if not q or best * 2 <= len(q):       # need MORE than half of the question's terms, else abstain
        return []
    ties = sorted((t for t in scored if t[0] == best), key=lambda t: (-t[1], -t[2]))
    top = [t for t in ties if t[4] == ties[0][4]][:limit]      # ties only within the best-ranked chunk
    return [(t[3], t[4]) for t in top]


_HEADER = re.compile(r"^\[([A-Za-z0-9_.\-]+#\d+)\][^\n]*\n(.*?)(?=\n\n\[|\Z)", re.S | re.M)


class ExtractiveDemoLLM:
    provider = "demo"
    model = "extractive-demo"

    def generate(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        names = {t["function"]["name"] for t in tools}
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        question = messages[last_user]["content"]
        tool_msgs = [m for m in messages[last_user + 1:] if m["role"] == "tool"]
        approx = Usage(sum(len(str(m.get("content", ""))) for m in messages) // 4 + len(system) // 4, 60)

        if not tool_msgs:
            if _SMALL_TALK.match(question):
                return LLMResponse(text=GREETING, usage=approx, model=self.model)
            claim = _CLAIM.search(question)
            low = question.lower()
            if claim and any(w in low for w in ("escalat", "eskalier", "escalad")) and "escalate_claim" in names:
                tc = ToolCallReq("d1", "escalate_claim", {"claim_id": claim.group(), "reason": question[:300]})
            elif claim and "get_claim_status" in names:
                tc = ToolCallReq("d1", "get_claim_status", {"claim_id": claim.group()})
            else:
                tc = ToolCallReq("d1", "search_policy_documents", {"query": question})
            return LLMResponse(tool_calls=[tc], usage=approx, model=self.model)

        parts: list[str] = []
        for m in tool_msgs:
            body, name = m["content"], m.get("name", "")
            if name == "search_policy_documents":
                if "NO_RELEVANT_CLAUSES" in body:
                    parts.append("The policy documents do not state this.")
                    continue
                chunks = [(h.group(1), h.group(2)) for h in _HEADER.finditer(body)]
                chosen = pick_sentences(question, chunks)
                if chosen:
                    parts.append("According to the policy: " + " ".join(f"{sent} [{cid}]" for sent, cid in chosen))
                else:
                    parts.append("The policy documents do not state this.")
            elif name == "get_claim_status":
                try:
                    d = json.loads(body)
                    parts.append(describe_claim(d))
                except (ValueError, KeyError):
                    parts.append(f"The claim lookup failed: {body[:120]}")
            elif name == "escalate_claim":
                rej = re.match(r"REJECTED: a supervisor rejected this action(?: \((.*?)\))?\.", body)
                if rej:
                    why = f" Comment from the supervisor: {rej.group(1)}." if rej.group(1) else ""
                    parts.append("The escalation was rejected by a supervisor and was not performed." + why)
                else:
                    parts.append(humanize_json_in_text(body[:400]) if body.lstrip().startswith("{") else body[:300])
            else:
                parts.append(humanize_json_in_text(body[:300]))
        return LLMResponse(text=" ".join(parts) or "No result.", usage=approx, model=self.model)


__all__ = ["ScriptedLLM", "ExtractiveDemoLLM", "text", "call"]
