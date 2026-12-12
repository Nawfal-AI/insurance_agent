from __future__ import annotations

from insurance_agent.llm.base import Usage


def compute_cost(model: str, usage: Usage, table: dict) -> tuple[float, bool]:
    """Returns (usd, priced). `priced` is False when the model has no non-zero price configured."""
    p = (table or {}).get(model)
    if not p or (not p.get("input") and not p.get("output")):
        return 0.0, False
    return (usage.input_tokens * p.get("input", 0) + usage.output_tokens * p.get("output", 0)) / 1_000_000, True
