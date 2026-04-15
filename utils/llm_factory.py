import os
from google.adk.models.lite_llm import LiteLlm

# Ollama runs locally and can be slow on large contexts.
# Give it a generous ceiling so the pipeline never times out mid-generation.
_OLLAMA_TIMEOUT = 3600  # 1 hour


def make_llm(model: str | None = None, **kwargs) -> LiteLlm:
    """
    Create a LiteLlm instance for the given model.
    Automatically applies a high timeout when the model is served by Ollama
    so that long local inference runs don't hit LiteLLM's 600s default.

    Args:
        model: LiteLLM model string. Defaults to the MODEL env var.
        **kwargs: Additional arguments forwarded to LiteLlm (e.g. temperature).
    """
    model = model or os.getenv("MODEL")
    if model and model.startswith("ollama"):
        kwargs.setdefault("timeout", _OLLAMA_TIMEOUT)
        kwargs.setdefault("api_base", os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"))
    return LiteLlm(model=model, **kwargs)
