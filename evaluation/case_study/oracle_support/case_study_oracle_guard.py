"""Autouse guard of the oracle: every oracle test runs against the real target library.

Loaded by the oracle's conftest (`pytest_plugins`). Before and after each test it fails the test when
a target library module is not the installed distribution's file, or a source library is loaded or
importable. `guard.json` next to this file is written by the harness from the subject.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from case_study_env import check

SPEC = json.loads((Path(__file__).parent / "guard.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def case_study_environment_guard():
    problems = check(SPEC)["problems"]
    if problems:
        pytest.fail("oracle guard: " + "; ".join(problems), pytrace=False)
    yield
    problems = check(SPEC)["problems"]
    if problems:
        pytest.fail("oracle guard after the test: " + "; ".join(problems), pytrace=False)
