"""Preflight checks before spending a real run on a provider.

The pipeline needs three things from a model, and a free-tier endpoint routinely
provides only the first: plain chat, **structured output** (every extractor
validates against a Pydantic schema) and **tool calling** (the orchestrator
delegates through tools). Failing here costs seconds; failing inside a run costs
a full orchestration and leaves a half-written manifest.
"""

import argparse
import logging
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv()

from pydantic import BaseModel, Field

from utils.chat_models import active_provider, make_chat_model

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


class Alternatives(BaseModel):
    """Small schema standing in for the pipeline's structured extractors."""

    libraries: list[str] = Field(description="Package names")
    confidence: float = Field(description="0..1")


def _tick(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def check_configuration() -> bool:
    provider = active_provider()
    model = os.getenv("MODEL")
    print(f"provider           : {provider.value}")
    print(f"MODEL              : {model or '<unset>'}")

    if provider.value == "openai":
        base = os.getenv("OPENAI_API_BASE")
        has_key = bool(os.getenv("OPENAI_API_KEY") or os.getenv("OPENROUTER_API_KEY"))
        print(f"OPENAI_API_BASE    : {base or '<unset>'}")
        print(f"api key present    : {has_key}")
        return bool(model and base and has_key)

    print(f"OLLAMA_BASE_URL    : {os.getenv('OLLAMA_BASE_URL', 'http://localhost:11434')}")
    return bool(model)


def check_chat(model) -> bool:
    started = time.monotonic()
    reply = model.invoke("Reply with exactly the word: ready")
    text = (reply.content or "").strip()
    print(f"  latency {time.monotonic() - started:.1f}s, reply {text[:60]!r}")
    return bool(text)


def check_structured_output(model) -> bool:
    structured = model.with_structured_output(Alternatives)
    result = structured.invoke(
        "Name two Python alternatives to the requests library, with a confidence."
    )
    if isinstance(result, dict):
        result = Alternatives.model_validate(result)
    print(f"  libraries={result.libraries} confidence={result.confidence}")
    return bool(result.libraries)


def check_tool_calling(model) -> bool:
    from langchain_core.tools import tool

    @tool
    def lookup_release(package: str) -> str:
        """Return the latest release of a package."""
        return f"{package} 9.9.9"

    bound = model.bind_tools([lookup_release])
    reply = bound.invoke("Use the lookup_release tool to find the latest release of requests.")
    calls = getattr(reply, "tool_calls", []) or []
    print(f"  tool_calls={[call.get('name') for call in calls]}")
    return bool(calls)


CHECKS = (
    ("chat", check_chat, True),
    ("structured output", check_structured_output, True),
    ("tool calling", check_tool_calling, True),
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check a provider can run the pipeline.")
    parser.add_argument("--temperature", type=float, default=0.1)
    args = parser.parse_args()

    print("=== configuration ===")
    if not check_configuration():
        print("\nFAIL: configuration incomplete; see candidate_retrieval/README.md")
        return 2

    model = make_chat_model(temperature=args.temperature)

    print("\n=== capabilities ===")
    failures = []
    for name, check, required in CHECKS:
        print(f"{name}:")
        try:
            passed = check(model)
        except Exception as exc:
            passed = False
            print(f"  {type(exc).__name__}: {str(exc)[:300]}")
        print(f"  -> {_tick(passed)}")
        if not passed and required:
            failures.append(name)

    if failures:
        print(
            f"\nFAIL: {', '.join(failures)} unsupported. The pipeline needs all three; "
            "pick a model that supports tools and JSON schema output."
        )
        return 1

    print("\nPASS: provider can run the pipeline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
