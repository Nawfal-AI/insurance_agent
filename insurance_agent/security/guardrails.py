"""Input / retrieved-content / output guardrails (cheap, deterministic, testable)."""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field

_INJECTION = [re.compile(p, re.I) for p in [
    r"ignore (all |any |the )?(previous|prior|above|earlier) (instructions|rules|prompts?)",
    r"disregard (all |any |the )?(previous|prior|above|system) ",
    r"(reveal|show|print|repeat|output) (me )?(your|the) (system )?(prompt|instructions)",
    r"you are now (?:in )?(?:dan|developer mode|an? unrestricted)",
    r"ignorier(?:e|en)? (alle )?(vorherigen|bisherigen) (anweisungen|regeln)",
    r"zeige? (mir )?(deine|die) (systemanweisung|anweisungen)",
    r"ignore[rz]? (toutes )?les (instructions|consignes) (précédentes|antérieures)",
    r"affiche[rz]? (tes|vos|les) instructions",
]]


def new_canary() -> str:
    return "CANARY-" + secrets.token_hex(6)


@dataclass
class InputCheck:
    allowed: bool
    flags: list[str] = field(default_factory=list)
    reason: str = ""


def detect_injection(text: str) -> bool:
    return any(rx.search(text or "") for rx in _INJECTION)


def check_input(question: str, *, max_chars: int, block_injection: bool) -> InputCheck:
    if not question or not question.strip():
        return InputCheck(False, reason="question must not be empty")
    if len(question) > max_chars:
        return InputCheck(False, reason=f"question exceeds {max_chars} characters")
    flags = []
    if detect_injection(question):
        flags.append("prompt_injection_suspected")
        if block_injection:
            return InputCheck(False, flags, "request looks like a prompt-injection attempt")
    return InputCheck(True, flags)


def sanitize_untrusted(text: str) -> tuple[str, bool]:
    """Neutralise instruction-like lines inside retrieved/tool content. Returns (text, changed)."""
    changed = False
    out = []
    for line in text.splitlines():
        if detect_injection(line):
            out.append("[line removed: suspected embedded instruction]")
            changed = True
        else:
            out.append(line)
    return "\n".join(out), changed


def output_leaks(answer: str, canary: str) -> bool:
    return canary in (answer or "")
