"""Parallel benchmark runs must not share a workspace or Docker image tags."""

from pathlib import Path

import pytest

from evaluation import timemachine_runner as runner


def test_image_tag_is_scoped_by_variant():
    task = {"repo_name": "Shokr/orderingSystem"}

    assert runner._image_tag(task, "codeql_current") == "timemachine_shokr__orderingsystem_codeql_current"
    assert runner._image_tag(task, "llm_legacy") != runner._image_tag(task, "codeql_current")


def test_workspace_dir_comes_from_env_with_a_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BENCH_WORKSPACE_DIR", raising=False)
    assert runner._workspace_dir() == Path("workspace/repos")

    monkeypatch.setenv("BENCH_WORKSPACE_DIR", "workspace/repos_llm")
    assert runner._workspace_dir() == Path("workspace/repos_llm")


def test_baseline_ablation_switch_is_read_from_env(monkeypatch: pytest.MonkeyPatch):
    from system_prompts import BASELINE_IN_PROMPT_ENV, baseline_in_prompt_enabled

    monkeypatch.delenv(BASELINE_IN_PROMPT_ENV, raising=False)
    assert baseline_in_prompt_enabled() is True
    monkeypatch.setenv(BASELINE_IN_PROMPT_ENV, "off")
    assert baseline_in_prompt_enabled() is False
