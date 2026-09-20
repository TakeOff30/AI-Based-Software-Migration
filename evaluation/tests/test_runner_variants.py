"""Parallel benchmark runs must not share a workspace or Docker image tags."""

from pathlib import Path

import pytest

from evaluation import timemachine_runner as runner


def test_image_tag_is_scoped_by_variant():
    task = {"repo_name": "Shokr/orderingSystem"}

    assert runner._image_tag(task, "orchestrator") == "timemachine_shokr__orderingsystem_orchestrator"
    assert runner._image_tag(task, "ablation") != runner._image_tag(task, "orchestrator")


def test_variant_comes_from_env_with_a_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BENCH_VARIANT", raising=False)
    assert runner._variant() == "orchestrator"

    monkeypatch.setenv("BENCH_VARIANT", "baseline_off")
    assert runner._variant() == "baseline_off"


def test_workspace_dir_comes_from_env_with_a_default(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("BENCH_WORKSPACE_DIR", raising=False)
    assert runner._workspace_dir() == Path("workspace/repos")

    monkeypatch.setenv("BENCH_WORKSPACE_DIR", "workspace/repos_b")
    assert runner._workspace_dir() == Path("workspace/repos_b")

