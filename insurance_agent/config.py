"""Configuration: YAML file + environment overrides. No globals, no import-time side effects."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "configs" / "agent.yaml"


class Config:
    """Thin wrapper over a nested dict with dotted-path access."""

    def __init__(self, data: dict[str, Any]):
        self._d = data

    def get(self, path: str, default: Any = None) -> Any:
        cur: Any = self._d
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def set(self, path: str, value: Any) -> None:
        parts = path.split(".")
        cur = self._d
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = value

    def as_dict(self) -> dict[str, Any]:
        return copy.deepcopy(self._d)

    def resolve_path(self, path: str) -> Path:
        p = Path(self.get(path))
        return p if p.is_absolute() else ROOT / p


_ENV_MAP = {
    "LLM_PROVIDER": "llm.provider",
    "LLM_FALLBACK_PROVIDER": "llm.fallback_provider",
    "ANTHROPIC_MODEL": "llm.models.anthropic",
    "OPENAI_MODEL": "llm.models.openai",
    "GROQ_MODEL": "llm.models.groq",
    "GEMINI_MODEL": "llm.models.google",
    "OLLAMA_MODEL": "llm.models.ollama",
    "EMBEDDER_KIND": "retrieval.embedder.kind",
    "CORPUS_DIR": "retrieval.corpus_dir",
    "INDEX_DIR": "retrieval.index_dir",
    "DATABASE_PATH": "storage.database_path",
    "CLAIMS_API_BASE_URL": "tools.claims_api.base_url",
    "FX_API_BASE_URL": "tools.fx_api.base_url",
}


def load_config(path: str | os.PathLike | None = None, env: dict[str, str] | None = None) -> Config:
    env = os.environ if env is None else env
    path = Path(path or env.get("AGENT_CONFIG", DEFAULT_CONFIG_PATH))
    with open(path, encoding="utf-8") as f:
        cfg = Config(yaml.safe_load(f))
    for var, dotted in _ENV_MAP.items():
        if env.get(var):
            cfg.set(dotted, env[var])
    return cfg


def environment(env: dict[str, str] | None = None) -> str:
    return (os.environ if env is None else env).get("ENVIRONMENT", "development").lower()
