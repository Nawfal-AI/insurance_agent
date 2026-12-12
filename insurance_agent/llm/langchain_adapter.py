"""LangChain chat-model adapter (Anthropic / OpenAI / Groq / Google / Ollama).

Uses plain dict messages and OpenAI-style tool schemas so no langchain message classes are
imported here, and the adapter can be unit-tested with a fake chat model. Retries and fallback
are owned by the agent runner, so provider-level retries are disabled.

NOTE: exercised in unit tests against a fake model; not exercised against live provider APIs in CI.
"""
from __future__ import annotations

import os

from insurance_agent.llm.base import LLMError, LLMResponse, ToolCallReq, Usage


def extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            b.get("text", "") if isinstance(b, dict) and b.get("type") == "text" else getattr(b, "text", "")
            for b in content
        )
    return str(content) if content else ""


def build_chat_model(provider: str, model: str, temperature: float, max_tokens: int, timeout_s: float):
    if provider == "anthropic":
        from langchain_anthropic import ChatAnthropic
        return ChatAnthropic(model=model, temperature=temperature, max_tokens=max_tokens,
                             timeout=timeout_s, max_retries=0)
    if provider == "openai":
        from langchain_openai import ChatOpenAI
        return ChatOpenAI(model=model, temperature=temperature, max_tokens=max_tokens,
                          timeout=timeout_s, max_retries=0)
    if provider == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(model=model, temperature=temperature, max_tokens=max_tokens,
                        timeout=timeout_s, max_retries=0)
    if provider == "google":
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(model=model, temperature=temperature, max_output_tokens=max_tokens)
    if provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(model=model, temperature=temperature, num_predict=max_tokens)
    raise ValueError(f"Unknown LLM provider: {provider!r}")


def _is_transient(exc: Exception) -> tuple[bool, bool]:
    name, msg = type(exc).__name__.lower(), str(exc).lower()
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    timeout = "timeout" in name or "timed out" in msg
    transient = timeout or "connection" in name or "ratelimit" in name or "overloaded" in msg \
        or status in (408, 409, 429, 500, 502, 503, 504, 529) or "rate limit" in msg
    return bool(transient), bool(timeout)


class LangChainClient:
    def __init__(self, provider: str, model: str, chat_model):
        self.provider = provider
        self.model = model
        self._model = chat_model

    @classmethod
    def from_config(cls, cfg, provider: str) -> "LangChainClient":
        model = cfg.get(f"llm.models.{provider}")
        if not model:
            raise ValueError(f"No model configured for provider {provider!r}")
        chat = build_chat_model(provider, model, cfg.get("llm.temperature", 0),
                                cfg.get("llm.max_tokens", 1024), cfg.get("llm.timeout_s", 30))
        return cls(provider, model, chat)

    @staticmethod
    def to_lc_messages(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                out.append({"role": "assistant", "content": m.get("content", ""),
                            "tool_calls": [{"name": t["name"], "args": t["args"], "id": t["id"],
                                            "type": "tool_call"} for t in m["tool_calls"]]})
            elif m["role"] == "tool":
                out.append({"role": "tool", "content": m["content"], "tool_call_id": m["tool_call_id"],
                            "name": m.get("name", "")})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def generate(self, system: str, messages: list[dict], tools: list[dict]) -> LLMResponse:
        bound = self._model.bind_tools(tools) if tools else self._model
        try:
            msg = bound.invoke(self.to_lc_messages(system, messages))
        except Exception as exc:  # provider SDK errors differ wildly; classify, don't leak types upward
            transient, timeout = _is_transient(exc)
            raise LLMError(f"{type(exc).__name__}: {exc}", transient=transient, timeout=timeout) from exc
        meta = getattr(msg, "usage_metadata", None) or {}
        calls = [ToolCallReq(id=tc.get("id") or f"call_{i}", name=tc["name"], args=tc.get("args") or {})
                 for i, tc in enumerate(getattr(msg, "tool_calls", None) or [])]
        return LLMResponse(
            text=extract_text(getattr(msg, "content", "")),
            tool_calls=calls,
            usage=Usage(int(meta.get("input_tokens", 0)), int(meta.get("output_tokens", 0))),
            model=self.model,
        )


def make_client(cfg, provider: str | None = None):
    provider = (provider or cfg.get("llm.provider", "groq")).lower()
    if provider == "demo":
        from insurance_agent.llm.scripted import ExtractiveDemoLLM
        return ExtractiveDemoLLM()
    if provider in {"anthropic", "openai", "groq", "google", "ollama"}:
        key = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "groq": "GROQ_API_KEY",
               "google": "GOOGLE_API_KEY"}.get(provider)
        if key and not os.environ.get(key):
            raise RuntimeError(f"{key} is not set but LLM_PROVIDER={provider}")
    return LangChainClient.from_config(cfg, provider)
