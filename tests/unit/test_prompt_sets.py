"""`PROMPT_SET` selects the rewired prompts (default) or the pre-CodeQL legacy ones."""

import pytest

from system_prompts import load_prompt, resolve_prompt_set


def test_default_prompt_set_is_current(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PROMPT_SET", raising=False)
    assert resolve_prompt_set() == "current"
    assert resolve_prompt_set("legacy") == "legacy"
    with pytest.raises(ValueError, match="PROMPT_SET"):
        resolve_prompt_set("v0")


def test_legacy_migrator_prompt_predates_the_baseline_section():
    current = load_prompt("code_migrator", "current")
    legacy = load_prompt("code_migrator", "legacy")

    assert "Baseline test run" in current
    assert "Baseline test run" not in legacy


def test_prompts_without_a_legacy_variant_fall_back_to_the_current_file():
    assert load_prompt("migration_executor", "legacy") == load_prompt("migration_executor", "current")
