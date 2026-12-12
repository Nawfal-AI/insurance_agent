"""Turns raw JSON that leaks into an answer into plain sentences.

Tool results are JSON strings. A model (or the offline demo model) may paste one into its reply; users must never see
that. `humanize_json_in_text` finds JSON objects inside free text and replaces each with readable wording. Text
without JSON is returned unchanged, so it is safe to run on every answer.
"""
from __future__ import annotations

import json
import re

_DECODER = json.JSONDecoder()
_FENCE = re.compile(r"```(?:json)?\s*([\[{].*?[\]}])\s*```", re.S | re.I)


def money(value) -> str:
    return f"CHF {float(value):,.2f}"


def describe_claim(d: dict) -> str:
    status = str(d["status"]).replace("_", " ")
    cover = f" ({str(d['coverage']).replace('_', ' ')})" if d.get("coverage") else ""
    return f"Claim {d['claim_id']}{cover} is currently {status}, with a claimed amount of {money(d['amount_chf'])}."


def describe_escalation(d: dict) -> str:
    text = f"Escalation ticket {d['ticket_id']} was created for claim {d['claim_id']}."
    if d.get("reason"):
        text += f' Reason given: "{str(d["reason"]).strip()}"'
    return text


def _label(key: str) -> str:
    return str(key).replace("_", " ").strip().capitalize()


def _value(v) -> str:
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (dict, list)):
        return ", ".join(f"{_label(k)} {_value(x)}" for k, x in v.items()) if isinstance(v, dict) \
            else ", ".join(_value(x) for x in v)
    return str(v)


def describe_object(d: dict) -> str:
    """Readable rendering of a JSON object: known shapes get a sentence, anything else a short list."""
    try:
        if {"ticket_id", "claim_id"} <= d.keys():
            return describe_escalation(d)
        if {"claim_id", "status", "amount_chf"} <= d.keys():
            return describe_claim(d)
    except (ValueError, TypeError):
        pass
    return "; ".join(f"{_label(k)}: {_value(v)}" for k, v in d.items())


def humanize_json_in_text(text: str) -> str:
    if not text or ("{" not in text):
        return text
    text = _FENCE.sub(lambda m: m.group(1), text)          # drop ```json fences around a block
    out, i = [], 0
    while i < len(text):
        ch = text[i]
        if ch == "{" or (ch == "[" and text[i + 1:i + 2] == "{"):
            try:
                obj, end = _DECODER.raw_decode(text, i)
            except ValueError:
                obj = None
            if isinstance(obj, dict):
                out.append(describe_object(obj))
                i = end
                continue
            if isinstance(obj, list) and all(isinstance(x, dict) for x in obj):
                out.append(" ".join(describe_object(x) for x in obj))
                i = end
                continue
        out.append(ch)
        i += 1
    return "".join(out)
