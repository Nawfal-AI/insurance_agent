"""Stand-in for the cantonal claims system (stdlib only). It exists so the tool-calling layer talks to a real
HTTP service with auth, idempotency keys and failure modes in dev/CI/docker-compose. In production set
CLAIMS_API_BASE_URL / CLAIMS_API_TOKEN to the real system; the agent code does not change.

    python -m insurance_agent.mock_claims --port 9000
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from insurance_agent.config import ROOT
from insurance_agent.structured import CLAIMS_SCHEMA, load_csv

_CLAIM = re.compile(r"^/claims/(CLM-\d{4}-\d{4})(/escalate)?$")


class Handler(BaseHTTPRequestHandler):
    server: "ClaimsServer"

    def log_message(self, *a):          # quiet
        pass

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _gate(self) -> bool:
        if self.server.fail_next > 0:
            self.server.fail_next -= 1
            self._send(503, {"error": "temporarily unavailable"})
            return False
        if self.server.token and self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self._send(401, {"error": "unauthorized"})
            return False
        return True

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if not self._gate():
            return
        m = _CLAIM.match(self.path)
        if not m or m.group(2):
            return self._send(404, {"error": "not found"})
        c = self.server.claims.get(m.group(1))
        if not c:
            return self._send(404, {"error": f"claim {m.group(1)} not found"})
        self._send(200, {
            "claim_id": c["claim_id"], "coverage": c["coverage"], "status": c["status"],
            "incident_date": c["incident_date"].isoformat(), "filed_date": c["filed_date"].isoformat(),
            "days_incident_to_filing": (c["filed_date"] - c["incident_date"]).days,
            "amount_chf": float(c["amount_chf"]),
        })

    def do_POST(self):
        if not self._gate():
            return
        m = _CLAIM.match(self.path)
        if not m or not m.group(2):
            return self._send(404, {"error": "not found"})
        key = self.headers.get("Idempotency-Key")
        if not key:
            return self._send(400, {"error": "Idempotency-Key header required"})
        if m.group(1) not in self.server.claims:
            return self._send(404, {"error": "claim not found"})
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid JSON"})
        if key in self.server.escalations:                 # replay -> same result, no duplicate side effect
            return self._send(200, {**self.server.escalations[key], "replayed": True})
        ticket = "ESC-" + hashlib.sha1(key.encode()).hexdigest()[:8].upper()
        rec = {"ticket_id": ticket, "claim_id": m.group(1), "status": "escalated", "reason": str(body.get("reason", ""))[:500]}
        self.server.escalations[key] = rec
        self._send(201, rec)


class ClaimsServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, claims: dict, token: str = ""):
        super().__init__(addr, Handler)
        self.claims, self.token = claims, token
        self.escalations: dict[str, dict] = {}
        self.fail_next = 0


def make_server(csv_path: str | Path | None = None, token: str = "", host: str = "127.0.0.1", port: int = 0) -> ClaimsServer:
    report = load_csv(csv_path or ROOT / "data" / "structured" / "claims.csv", CLAIMS_SCHEMA, unique="claim_id")
    if report.errors:
        raise SystemExit("claims data failed validation:\n" + "\n".join(map(str, report.errors)))
    return ClaimsServer((host, port), {r["claim_id"]: r for r in report.rows}, token)


def main() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--csv")
    args = ap.parse_args()
    srv = make_server(args.csv, os.environ.get("CLAIMS_API_TOKEN", ""), args.host, args.port)
    print(f"mock claims API on {args.host}:{args.port} ({len(srv.claims)} claims)")
    srv.serve_forever()


if __name__ == "__main__":
    main()
