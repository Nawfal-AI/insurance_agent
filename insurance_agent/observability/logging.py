"""Structured JSON logging + CloudWatch Embedded Metric Format (EMF) emission.

EMF lines on stdout become real CloudWatch metrics automatically (no agent, no PutMetricData),
which is what the dashboard and alarms in infra/aws/ read.
"""
from __future__ import annotations

import json
import logging
import sys
import time

from insurance_agent.security.pii import redact

NAMESPACE = "InsuranceAgent"
SERVICE = "insurance-agent"


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = getattr(record, "payload", None)
        if payload is None:
            payload = {"message": record.getMessage()}
        base = {"ts": round(time.time(), 3), "level": record.levelname, "logger": record.name}
        return json.dumps({**base, **payload}, default=str)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    if any(getattr(h, "_insurance_agent", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._insurance_agent = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    root.setLevel(level)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields) -> None:
    clean = {k: (redact(v) if isinstance(v, str) else v) for k, v in fields.items()}
    logger.log(level, event, extra={"payload": {"event": event, **clean}})


def emit_emf(logger: logging.Logger, metrics: dict[str, tuple[float, str]], dimensions: dict[str, str]) -> None:
    """metrics: {name: (value, unit)}; dimensions: {name: value}. One dimension set per call."""
    record = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [{
                "Namespace": NAMESPACE,
                "Dimensions": [list(dimensions.keys())],
                "Metrics": [{"Name": n, "Unit": u} for n, (_, u) in metrics.items()],
            }],
        },
        **dimensions,
        **{n: v for n, (v, _) in metrics.items()},
    }
    logger.info("emf", extra={"payload": record})
