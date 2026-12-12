from __future__ import annotations

import json
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPORTS = HERE / "reports"


def load_golden(path: Path | None = None) -> list[dict]:
    with open(path or HERE / "golden.jsonl", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def load_thresholds() -> dict:
    return yaml.safe_load((HERE.parent / "configs" / "eval_thresholds.yaml").read_text())


def write_report(name: str, payload: dict) -> Path:
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"{name}_{time.strftime('%Y%m%dT%H%M%S')}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    return path


def gate(metrics: dict, thresholds: dict) -> list[str]:
    """thresholds: {metric: {min: x} | {max: y}} -> list of violations."""
    bad = []
    for name, rule in thresholds.items():
        v = metrics.get(name)
        if v is None:
            bad.append(f"{name}: no value")
        elif "min" in rule and v < rule["min"]:
            bad.append(f"{name}={v} < min {rule['min']}")
        elif "max" in rule and v > rule["max"]:
            bad.append(f"{name}={v} > max {rule['max']}")
    return bad
