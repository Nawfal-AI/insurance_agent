"""Print a trace as a tree and point at the root-cause span.

    python scripts/trace_view.py <trace_id> [--db data/runtime/agent.db]
    python scripts/trace_view.py --failures [--db ...]      # list recent failed runs with their root cause
"""
import argparse

from insurance_agent.observability.tracing import render_tree, root_cause
from insurance_agent.store import Store

ap = argparse.ArgumentParser()
ap.add_argument("trace_id", nargs="?")
ap.add_argument("--db", default="data/runtime/agent.db")
ap.add_argument("--failures", action="store_true")
a = ap.parse_args()
if a.trace_id == "failures":          # `python scripts/trace_view.py failures` is the same as the failures flag
    a.trace_id, a.failures = None, True
store = Store(a.db)
if a.failures:
    rows = store._all("SELECT run_id, trace_id, user, failure_stage, created_at FROM runs "
                      "WHERE failure_stage IS NOT NULL ORDER BY created_at DESC LIMIT 20")
    for r in rows:
        cause = root_cause(store.get_trace(r["trace_id"]))
        where = f"{cause['name']}: {cause['error']['message']}" if cause and cause.get("error") else "n/a"
        print(f"{r['trace_id']}  stage={r['failure_stage']:<18} cause={where}")
elif a.trace_id:
    spans = store.get_trace(a.trace_id)
    print(render_tree(spans) if spans else "trace not found")
else:
    ap.error("give a trace_id or --failures")
