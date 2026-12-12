"""Production monitoring: accuracy proxies, cost and latency over a rolling window, evaluated against SLOs."""
from __future__ import annotations

import math
import time
from collections import Counter


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(pct / 100 * len(s)) - 1)]       # nearest-rank


def compute_status(store, cfg, now: float | None = None) -> dict:
    now = now or time.time()
    window = cfg.get("slo.window_minutes", 60)
    since = now - window * 60
    runs = store.runs_since(since)
    n = len(runs)
    lat = [r["latency_ms"] for r in runs]
    failed = [r for r in runs if r["status"] == "failed"]
    answered = [r for r in runs if r["status"] == "completed"]
    grounded = [r for r in answered if r["grounded"] == 1]
    cost = sum(r["cost_usd"] for r in runs)
    unpriced = sum(1 for r in runs if not r["priced"])
    fb = store.feedback_since(since)
    fb_n = fb["up"] + fb["down"]
    stats = {
        "window_minutes": window, "runs": n,
        "latency_ms": {"p50": percentile(lat, 50), "p95": percentile(lat, 95), "p99": percentile(lat, 99)},
        "error_rate": round(len(failed) / n, 4) if n else None,
        "grounded_rate": round(len(grounded) / len(answered), 4) if answered else None,
        "cost_usd": {"total": round(cost, 6), "avg_per_run": round(cost / n, 6) if n else None,
                     "unpriced_runs": unpriced},
        "tokens": {"input": sum(r["input_tokens"] for r in runs), "output": sum(r["output_tokens"] for r in runs)},
        "avg_steps": round(sum(r["steps"] for r in runs) / n, 2) if n else None,
        "failure_stages": dict(Counter(r["failure_stage"] for r in runs if r["failure_stage"])),
        "feedback": {**fb, "positive_rate": round(fb["up"] / fb_n, 4) if fb_n else None},
        "pending_approvals": len(store.pending_approvals()),
    }

    alerts: list[dict] = []

    def alert(name, severity, value, threshold, message):
        alerts.append({"name": name, "severity": severity, "value": value, "threshold": threshold, "message": message})

    min_n = cfg.get("slo.min_samples", 20)
    if n >= min_n:
        p95, thr = stats["latency_ms"]["p95"], cfg.get("slo.p95_latency_ms")
        if thr and p95 is not None and p95 > thr:
            alert("latency_p95", "warning", p95, thr, f"p95 latency {p95:.0f} ms exceeds {thr} ms")
        thr = cfg.get("slo.max_error_rate")
        if thr is not None and stats["error_rate"] > thr:
            alert("error_rate", "critical", stats["error_rate"], thr, "run failure rate above SLO")
        thr = cfg.get("slo.min_grounded_rate")
        if thr is not None and stats["grounded_rate"] is not None and stats["grounded_rate"] < thr:
            alert("grounded_rate", "critical", stats["grounded_rate"], thr,
                  "share of answers passing the grounding verifier is below SLO (possible retrieval/model regression)")
        thr = cfg.get("slo.max_avg_cost_usd")
        if thr and stats["cost_usd"]["avg_per_run"] is not None and stats["cost_usd"]["avg_per_run"] > thr:
            alert("avg_cost", "warning", stats["cost_usd"]["avg_per_run"], thr, "average cost per run above budget")
    if n and unpriced == n:
        alert("pricing_unconfigured", "info", unpriced, 0,
              "no model price configured (llm.pricing_usd_per_mtok): cost figures are 0 and NOT meaningful")
    fb_thr, fb_min = cfg.get("slo.min_positive_feedback_rate"), cfg.get("slo.min_feedback_samples", 10)
    if fb_thr and fb_n >= fb_min and stats["feedback"]["positive_rate"] < fb_thr:
        alert("user_feedback", "warning", stats["feedback"]["positive_rate"], fb_thr, "positive feedback rate below SLO")

    stats["alerts"] = alerts
    stats["insufficient_data"] = n < min_n
    stats["healthy"] = not any(a["severity"] in ("critical", "warning") for a in alerts)
    return stats
