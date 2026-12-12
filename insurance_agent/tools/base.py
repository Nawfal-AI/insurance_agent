"""Tool registry: JSON-schema argument validation, role-based permissions, approval flags, timeouts."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable


class ToolError(Exception):
    """Handled, model-visible failure. `stage` maps to tracing.STAGES."""

    def __init__(self, message: str, stage: str = "tool_error"):
        super().__init__(message)
        self.stage = stage


@dataclass
class ToolResult:
    text: str
    meta: dict = field(default_factory=dict)      # e.g. {"chunks": {chunk_id: text}, "empty": True}


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., "str | ToolResult"]
    allowed_roles: frozenset = frozenset({"caseworker", "supervisor", "admin"})
    writes: bool = False                          # side-effecting tool
    requires_approval: bool = False
    timeout_s: float = 10.0

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


def validate_args(schema: dict, args: Any) -> dict:
    """Strict-ish validation for the JSON-schema subset we use. Coerces numeric strings (common LLM quirk)."""
    if not isinstance(args, dict):
        raise ToolError("arguments must be an object", "invalid_args")
    props = schema.get("properties", {})
    out: dict = {}
    for req in schema.get("required", []):
        if req not in args:
            raise ToolError(f"missing required argument '{req}'", "invalid_args")
    extra = set(args) - set(props)
    if extra and schema.get("additionalProperties", False) is False:
        raise ToolError(f"unexpected argument(s): {sorted(extra)}", "invalid_args")
    for name, val in args.items():
        spec = props[name]
        t = spec.get("type")
        if t in ("number", "integer") and isinstance(val, str):
            try:
                val = float(val) if t == "number" else int(val)
            except ValueError:
                raise ToolError(f"'{name}' must be a {t}", "invalid_args") from None
        if t == "integer" and isinstance(val, float) and val.is_integer():
            val = int(val)
        checks = {"string": str, "number": (int, float), "integer": int, "boolean": bool}
        if t in checks and (not isinstance(val, checks[t]) or (t != "boolean" and isinstance(val, bool))):
            raise ToolError(f"'{name}' must be a {t}", "invalid_args")
        if t == "string":
            if len(val) > spec.get("maxLength", 2000):
                raise ToolError(f"'{name}' is too long", "invalid_args")
            if "pattern" in spec and not re.fullmatch(spec["pattern"], val):
                raise ToolError(f"'{name}' has an invalid format", "invalid_args")
        if "enum" in spec and val not in spec["enum"]:
            raise ToolError(f"'{name}' must be one of {spec['enum']}", "invalid_args")
        if t in ("number", "integer"):
            if "minimum" in spec and val < spec["minimum"]:
                raise ToolError(f"'{name}' must be >= {spec['minimum']}", "invalid_args")
            if "maximum" in spec and val > spec["maximum"]:
                raise ToolError(f"'{name}' must be <= {spec['maximum']}", "invalid_args")
        out[name] = val
    return out


class ToolRegistry:
    def __init__(self, tools: list[ToolSpec] | None = None):
        self._tools: dict[str, ToolSpec] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas_for(self, role: str) -> list[dict]:
        """Least privilege: the model is only shown tools its principal may use."""
        return [t.schema() for t in self._tools.values() if role in t.allowed_roles]
