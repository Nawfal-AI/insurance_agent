"""SQLite-backed operational store: runs, spans, audit log, feedback.

Design note: this holds *operational* state (pending approvals, recent runs for SLO checks).
Durable observability lives in CloudWatch (JSON logs + EMF metrics). SQLite is single-writer,
so run ONE task per store; for several tasks swap this class for Postgres (same interface).
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, trace_id TEXT NOT NULL, user TEXT NOT NULL, role TEXT NOT NULL,
  status TEXT NOT NULL, question TEXT, answer TEXT, grounded INTEGER, failure_stage TEXT, error TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, latency_ms REAL DEFAULT 0, steps INTEGER DEFAULT 0,
  input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0,
  priced INTEGER DEFAULT 1, tool_calls INTEGER DEFAULT 0, model TEXT, config_version TEXT,
  state_json TEXT, pending_json TEXT, result_json TEXT
);
CREATE INDEX IF NOT EXISTS runs_created ON runs(created_at);
CREATE INDEX IF NOT EXISTS runs_user_created ON runs(user, created_at);
CREATE TABLE IF NOT EXISTS spans (
  trace_id TEXT NOT NULL, span_id TEXT PRIMARY KEY, parent_id TEXT, name TEXT, kind TEXT,
  start_ts REAL, end_ts REAL, duration_ms REAL, status TEXT, attrs_json TEXT, error_json TEXT
);
CREATE INDEX IF NOT EXISTS spans_trace ON spans(trace_id);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, user TEXT, role TEXT, action TEXT NOT NULL,
  resource TEXT, outcome TEXT NOT NULL, detail_json TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, run_id TEXT NOT NULL, user TEXT NOT NULL,
  rating TEXT NOT NULL, comment TEXT
);
"""

_RUN_COLS = {
    "trace_id", "user", "role", "status", "question", "answer", "grounded", "failure_stage", "error",
    "latency_ms", "steps", "input_tokens", "output_tokens", "cost_usd", "priced", "tool_calls", "model",
    "config_version", "state_json", "pending_json", "result_json",
}


class Store:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(_SCHEMA)
            self._db.commit()

    def _exec(self, sql: str, args: tuple = ()):
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _all(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def ping(self) -> bool:
        self._all("SELECT 1")
        return True

    # ---- runs -------------------------------------------------------------
    def upsert_run(self, run_id: str, **fields) -> None:
        unknown = set(fields) - _RUN_COLS
        if unknown:
            raise ValueError(f"unknown run columns: {unknown}")
        now = time.time()
        with self._lock:
            exists = self._db.execute("SELECT 1 FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if exists:
                if fields:
                    sets = ", ".join(f"{k}=?" for k in fields) + ", updated_at=?"
                    self._db.execute(f"UPDATE runs SET {sets} WHERE run_id=?", (*fields.values(), now, run_id))
            else:
                cols = ["run_id", "created_at", "updated_at", *fields]
                self._db.execute(
                    f"INSERT INTO runs ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    (run_id, now, now, *fields.values()),
                )
            self._db.commit()

    def get_run(self, run_id: str) -> dict | None:
        rows = self._all("SELECT * FROM runs WHERE run_id=?", (run_id,))
        return rows[0] if rows else None

    def claim_pending(self, run_id: str) -> bool:
        """Atomic compare-and-set so two supervisors cannot both resume (and double-execute) one action."""
        cur = self._exec("UPDATE runs SET status='resuming', updated_at=? WHERE run_id=? AND status='pending_approval'",
                         (time.time(), run_id))
        return cur.rowcount == 1

    def pending_approvals(self) -> list[dict]:
        return self._all("SELECT run_id, trace_id, user, created_at, pending_json FROM runs "
                         "WHERE status='pending_approval' ORDER BY created_at")

    def runs_since(self, since_ts: float) -> list[dict]:
        return self._all("SELECT run_id, user, status, grounded, failure_stage, latency_ms, cost_usd, priced, "
                         "input_tokens, output_tokens, steps, tool_calls, created_at FROM runs "
                         "WHERE created_at>=? AND status!='pending_approval'", (since_ts,))

    def user_cost_since(self, user: str, since_ts: float) -> float:
        rows = self._all("SELECT COALESCE(SUM(cost_usd),0) AS c FROM runs WHERE user=? AND created_at>=?",
                         (user, since_ts))
        return float(rows[0]["c"])

    def purge_text_older_than(self, days: int) -> int:
        cutoff = time.time() - days * 86400
        cur = self._exec("UPDATE runs SET question=NULL, answer=NULL, result_json=NULL, state_json=NULL "
                         "WHERE created_at<? AND (question IS NOT NULL OR answer IS NOT NULL)", (cutoff,))
        return cur.rowcount

    # ---- spans ------------------------------------------------------------
    def save_span(self, s: dict) -> None:
        self._exec(
            "INSERT OR REPLACE INTO spans VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (s["trace_id"], s["span_id"], s["parent_id"], s["name"], s["kind"], s["start_ts"], s["end_ts"],
             s["duration_ms"], s["status"], json.dumps(s["attrs"], default=str),
             json.dumps(s["error"]) if s["error"] else None),
        )

    def get_trace(self, trace_id: str) -> list[dict]:
        rows = self._all("SELECT * FROM spans WHERE trace_id=? ORDER BY start_ts", (trace_id,))
        for r in rows:
            r["attrs"] = json.loads(r.pop("attrs_json") or "{}")
            r["error"] = json.loads(r.pop("error_json")) if r.get("error_json") else None
            r.pop("error_json", None)
        return rows

    # ---- audit / feedback ---------------------------------------------------
    def audit(self, user: str | None, role: str | None, action: str, resource: str | None,
              outcome: str, **detail) -> None:
        self._exec("INSERT INTO audit (ts,user,role,action,resource,outcome,detail_json) VALUES (?,?,?,?,?,?,?)",
                   (time.time(), user, role, action, resource, outcome, json.dumps(detail, default=str)))

    def audit_rows(self, limit: int = 100) -> list[dict]:
        return self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))

    def add_feedback(self, run_id: str, user: str, rating: str, comment: str | None) -> None:
        self._exec("INSERT INTO feedback (ts,run_id,user,rating,comment) VALUES (?,?,?,?,?)",
                   (time.time(), run_id, user, rating, comment))

    def feedback_since(self, since_ts: float) -> dict:
        rows = self._all("SELECT rating, COUNT(*) AS n FROM feedback WHERE ts>=? GROUP BY rating", (since_ts,))
        out = {"up": 0, "down": 0}
        out.update({r["rating"]: r["n"] for r in rows})
        return out
