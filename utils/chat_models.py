"""Build the chat model every graph node uses, for whichever provider is configured.

Two providers are supported: a local Ollama server, and any OpenAI-compatible
endpoint (OpenRouter, vLLM, LiteLLM, OpenAI itself). The provider is a deployment
concern, so it is chosen from the environment rather than at each call site.

Not every endpoint supports what this pipeline needs. Structured output and tool
calling are both required — the orchestrator delegates through tools, and every
extractor validates against a Pydantic schema — and many free-tier models provide
neither. `probe_provider` checks that before a run rather than after.
"""

from __future__ import annotations

import logging
import os
from enum import Enum

from langchain_core.language_models import BaseChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434"
DEFAULT_OLLAMA_NUM_CTX = 8192


class Provider(str, Enum):
    OLLAMA = "ollama"
    OPENAI = "openai"


def active_provider() -> Provider:
    """`LLM_PROVIDER` when set, otherwise inferred from which endpoint is configured."""
    configured = os.getenv("LLM_PROVIDER", "").strip().lower()
    if configured:
        try:
            return Provider(configured)
        except ValueError:
            raise ValueError(
                f"LLM_PROVIDER must be one of {[p.value for p in Provider]}, got {configured!r}"
            ) from None

    return Provider.OPENAI if os.getenv("OPENAI_API_BASE") else Provider.OLLAMA


def _require_model() -> str:
    model = os.getenv("MODEL")
    if not model:
        raise ValueError("MODEL env var is required to build a chat model")
    return model


def _openai_api_key() -> str:
    """OpenRouter keys are accepted under their own name so both can coexist."""
    key = os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY")
    if not key:
        raise ValueError(
            "An OpenAI-compatible provider needs OPENAI_API_KEY or OPENROUTER_API_KEY"
        )
    return key


def _openrouter_headers() -> dict[str, str]:
    """OpenRouter's optional attribution headers, sent only when configured.

    They affect nothing but OpenRouter's public rankings, so they stay opt-in
    rather than being invented from the repository name.
    """
    headers = {}
    referer = os.getenv("OPENROUTER_HTTP_REFERER")
    title = os.getenv("OPENROUTER_X_TITLE")
    if referer:
        headers["HTTP-Referer"] = referer
    if title:
        headers["X-Title"] = title
    return headers


def _ollama_options() -> dict:
    """Ollama request timeout and streaming mode, as the orchestrator used to set them."""
    options: dict = {}
    timeout_raw = os.getenv("OLLAMA_LLM_TIMEOUT", "").strip()
    if timeout_raw:
        options["client_kwargs"] = {"timeout": float(timeout_raw)}
    if os.getenv("OLLAMA_DISABLE_STREAMING_FOR_AGENTS", "").strip().lower() in ("1", "true", "yes", "on"):
        options["disable_streaming"] = True
    return options


def make_chat_model(*, temperature: float, num_predict: int | None = None) -> BaseChatModel:
    """Chat model for the configured provider, at the requested temperature.

    ``num_predict`` caps generated tokens: Ollama's own option, ``max_tokens`` on an
    OpenAI-compatible endpoint.
    """
    model = _require_model()
    provider = active_provider()

    if provider is Provider.OPENAI:
        # The client appends `/chat/completions`, so OPENAI_API_BASE must be the
        # API root (e.g. https://openrouter.ai/api/v1), not a full endpoint path.
        base_url = os.getenv("OPENAI_API_BASE")
        logger.info("Chat model %s via OpenAI-compatible endpoint %s", model, base_url)
        return ChatOpenAI(
            model=model,
            temperature=temperature,
            base_url=base_url,
            api_key=_openai_api_key(),
            timeout=float(os.getenv("LLM_TIMEOUT_SECONDS", "180")),
            max_retries=int(os.getenv("LLM_MAX_RETRIES", "2")),
            default_headers=_openrouter_headers() or None,
            max_tokens=num_predict,
        )

    logger.info("Chat model %s via Ollama", model)
    return ChatOllama(
        model=model,
        temperature=temperature,
        base_url=os.getenv("OLLAMA_BASE_URL", DEFAULT_OLLAMA_BASE_URL),
        num_ctx=int(os.getenv("OLLAMA_NUM_CTX", str(DEFAULT_OLLAMA_NUM_CTX))),
        num_predict=num_predict,
        **_ollama_options(),
    )
