"""Dependency-free metrics registry with Prometheus text exposition."""
from __future__ import annotations

import threading
from collections import defaultdict

LATENCY_BUCKETS_MS = (50, 100, 250, 500, 1000, 2000, 4000, 8000, 16000, 32000)


def _key(labels: dict | None) -> tuple:
    return tuple(sorted((labels or {}).items()))


def _fmt(labels: tuple) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{str(v).replace(chr(34), chr(39))}"' for k, v in labels) + "}"


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._counters: dict[str, dict[tuple, float]] = defaultdict(lambda: defaultdict(float))
        self._hists: dict[str, dict[tuple, list]] = defaultdict(dict)   # name -> labels -> [counts..., sum, n]
        self._help: dict[str, str] = {}

    def describe(self, name: str, text: str) -> None:
        self._help[name] = text

    def inc(self, name: str, value: float = 1.0, **labels) -> None:
        with self._lock:
            self._counters[name][_key(labels)] += value

    def observe(self, name: str, value: float, buckets=LATENCY_BUCKETS_MS, **labels) -> None:
        k = _key(labels)
        with self._lock:
            h = self._hists[name].setdefault(k, [0] * len(buckets) + [0.0, 0, buckets])
            for i, b in enumerate(buckets):
                if value <= b:
                    h[i] += 1
            h[-3] += value
            h[-2] += 1

    def counter_value(self, name: str, **labels) -> float:
        return self._counters[name].get(_key(labels), 0.0)

    def render_prometheus(self) -> str:
        out: list[str] = []
        with self._lock:
            for name, series in sorted(self._counters.items()):
                if name in self._help:
                    out.append(f"# HELP {name} {self._help[name]}")
                out.append(f"# TYPE {name} counter")
                for labels, v in sorted(series.items()):
                    out.append(f"{name}{_fmt(labels)} {v:g}")
            for name, series in sorted(self._hists.items()):
                if name in self._help:
                    out.append(f"# HELP {name} {self._help[name]}")
                out.append(f"# TYPE {name} histogram")
                for labels, h in sorted(series.items()):
                    buckets = h[-1]
                    for i, b in enumerate(buckets):
                        out.append(f"{name}_bucket{_fmt(labels + (('le', b),))} {h[i]}")
                    out.append(f"{name}_bucket{_fmt(labels + (('le', '+Inf'),))} {h[-2]}")
                    out.append(f"{name}_sum{_fmt(labels)} {h[-3]:g}")
                    out.append(f"{name}_count{_fmt(labels)} {h[-2]}")
        return "\n".join(out) + "\n"
