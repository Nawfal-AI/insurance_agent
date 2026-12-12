"""Provider-neutral LLM interface used by the agent loop."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class ToolCallReq:
    id: str
    name: str
    args: dict


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCallReq] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str = ""


class LLMError(Exception):
    def __init__(self, message: str, transient: bool = False, timeout: bool = False):
        super().__init__(message)
        self.transient = transient
        self.timeout = timeout


class LLMClient(Protocol):
    provider: str
    model: str

    def generate(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse: ...
