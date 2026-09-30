"""LLM provider settings from ``pipeline.toml`` ``[llm]`` and environment."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from utils.budget_tracker import load_llm_timeout_seconds

_PIPELINE_TOML = Path(__file__).resolve().parent.parent / "pipeline.toml"

LlmProvider = Literal["ollama", "vllm", "openrouter", "gemini"]

_DEFAULT_BASE_URLS: dict[LlmProvider, str] = {
    "ollama": "http://localhost:11434",
    "vllm": "http://localhost:8000/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    "gemini": "https://generativelanguage.googleapis.com",
}


@dataclass(frozen=True)
class LlmSettings:
    provider: LlmProvider
    model: str
    base_url: str
    timeout_seconds: float
    api_key: str | None = None
    #: OpenRouter ``provider`` routing object (e.g. pinned quantization); None lets OpenRouter route freely.
    provider_routing: dict | None = None


def _read_llm_toml_section() -> dict:
    if not _PIPELINE_TOML.is_file():
        return {}
    with _PIPELINE_TOML.open("rb") as handle:
        data = tomllib.load(handle)
    section = data.get("llm")
    return section if isinstance(section, dict) else {}


def _resolve_timeout(toml_section: dict) -> float:
    timeout_raw = (
        os.getenv("LLM_TIMEOUT", "").strip()
        or os.getenv("OLLAMA_LLM_TIMEOUT", "").strip()
    )
    if timeout_raw:
        return float(timeout_raw)
    if toml_section.get("timeout_seconds") is not None:
        return float(toml_section["timeout_seconds"])
    return load_llm_timeout_seconds()


def _resolve_api_key(provider: LlmProvider, toml_section: dict) -> str | None:
    if provider == "gemini":
        return os.getenv("GEMINI_API_KEY", "").strip() or None
    key_env = os.getenv("OPENROUTER_API_KEY", "").strip() or os.getenv("OPENAI_API_KEY", "").strip()
    if key_env:
        return key_env
    hint = toml_section.get("api_key_env")
    if isinstance(hint, str) and hint.strip():
        return os.getenv(hint.strip(), "").strip() or None
    if provider == "vllm":
        return os.getenv("OPENAI_API_KEY", "EMPTY").strip() or "EMPTY"
    return None


def _resolve_provider_routing(provider: LlmProvider) -> dict | None:
    raw = os.getenv("OPENROUTER_PROVIDER", "").strip()
    if provider != "openrouter" or not raw:
        return None
    try:
        routing = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"OPENROUTER_PROVIDER is not valid JSON: {exc}") from exc
    if not isinstance(routing, dict):
        raise ValueError("OPENROUTER_PROVIDER must be a JSON object (OpenRouter's provider routing)")
    return routing


def _normalize_provider(raw: str) -> LlmProvider:
    value = raw.strip().lower()
    if value in ("ollama", "vllm", "openrouter", "gemini"):
        return value  # type: ignore[return-value]
    raise ValueError(
        f"Invalid LLM_PROVIDER {raw!r}; expected one of: ollama, vllm, openrouter, gemini"
    )


def load_llm_settings() -> LlmSettings:
    """Load LLM config from ``[llm]`` in pipeline.toml, then apply env overrides."""
    toml_section = _read_llm_toml_section()

    provider_raw = str(toml_section.get("provider", "ollama"))
    if os.getenv("LLM_PROVIDER", "").strip():
        provider_raw = os.environ["LLM_PROVIDER"]
    provider = _normalize_provider(provider_raw)

    model = str(toml_section.get("model", "")).strip()
    if os.getenv("MODEL", "").strip():
        model = os.environ["MODEL"].strip()
    if not model:
        raise ValueError("MODEL is required (set in .env or pipeline.toml [llm].model)")

    base_url = ""
    if isinstance(toml_section.get("base_url"), str):
        base_url = toml_section["base_url"].strip()
    if os.getenv("OPENAI_API_BASE", "").strip():
        base_url = os.environ["OPENAI_API_BASE"].strip()
    if provider == "ollama" and os.getenv("OLLAMA_BASE_URL", "").strip():
        base_url = os.environ["OLLAMA_BASE_URL"].strip()
    if not base_url:
        base_url = _DEFAULT_BASE_URLS[provider]

    timeout_seconds = _resolve_timeout(toml_section)
    api_key = _resolve_api_key(provider, toml_section)

    if provider == "openrouter" and not api_key:
        raise ValueError(
            "OPENROUTER_API_KEY or OPENAI_API_KEY is required when LLM_PROVIDER=openrouter"
        )
    if provider == "gemini" and not api_key:
        raise ValueError("GEMINI_API_KEY is required when LLM_PROVIDER=gemini")

    return LlmSettings(
        provider=provider,
        model=model,
        base_url=base_url,
        timeout_seconds=timeout_seconds,
        api_key=api_key,
        provider_routing=_resolve_provider_routing(provider),
    )
