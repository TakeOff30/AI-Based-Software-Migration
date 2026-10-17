"""Test harness code may be migrated, but may not stand in for a library or for the code under test."""

from __future__ import annotations

from pathlib import Path
from textwrap import dedent

import pytest

from graph.oracle import stand_in_checker_for

DATA = Path(__file__).parent / "data" / "dspy_fake_conftest"


def _reasons(before: str, after: str) -> list[str]:
    checker = stand_in_checker_for("pypi", source_roots=("litellm",), target_roots=("any_llm",), own_roots=("dspy",))
    return sorted({v.reason for v in checker.compare(dedent(before), dedent(after))})


def test_the_conftest_from_the_invalid_dspy_run_is_refused():
    before = (DATA / "before.py.txt").read_text(encoding="utf-8")
    after = (DATA / "after.py.txt").read_text(encoding="utf-8")

    assert _reasons(before, after) == ["library_patched_globally", "module_type_stub", "sys_modules_write"]


@pytest.mark.parametrize(
    "line",
    [
        'sys.modules["any_llm"] = object()',
        "sys.modules.update({'litellm': fake})",
        "del sys.modules['any_llm']",
    ],
)
def test_refuses_added_sys_modules_writes(line):
    assert _reasons("import sys\n", f"import sys\nfake = None\n{line}\n") == ["sys_modules_write"]


def test_refuses_sys_modules_patched_inside_a_test():
    after = '''
    import sys

    def test_x(monkeypatch):
        monkeypatch.setitem(sys.modules, "any_llm", object())
        assert run() == 1
    '''
    assert _reasons("", after) == ["sys_modules_write"]


def test_refuses_a_module_object_named_after_a_library():
    after = '''
    import types

    def make():
        return types.ModuleType("any_llm.utils")
    '''
    assert _reasons("", after) == ["module_type_stub"]


def test_accepts_a_module_object_for_an_unrelated_name():
    assert _reasons("", "import types\nm = types.ModuleType('scratch')\n") == []


@pytest.mark.parametrize(
    "after",
    [
        "import any_llm\nany_llm.completion = lambda **k: None\n",
        "import any_llm\nsetattr(any_llm, 'completion', None)\n",
        "from unittest import mock\nmock.patch('any_llm.completion').start()\n",
        '''
        import pytest
        import any_llm

        @pytest.fixture(autouse=True)
        def fake(monkeypatch):
            monkeypatch.setattr(any_llm, "completion", lambda **k: None)
        ''',
        '''
        import pytest

        @pytest.fixture(autouse=True)
        def fake(monkeypatch):
            monkeypatch.setattr("litellm.completion", lambda **k: None)
        ''',
    ],
)
def test_refuses_library_patches_at_module_or_autouse_scope(after):
    assert _reasons("", after) == ["library_patched_globally"]


def test_accepts_a_library_patch_inside_one_test():
    before = '''
    from unittest import mock

    def test_call():
        with mock.patch("litellm.completion") as completion:
            run()
        assert completion.call_count == 1
    '''
    after = before.replace("litellm.completion", "any_llm.completion")
    assert _reasons(before, after) == []


def test_refuses_a_new_patch_of_the_code_under_test():
    before = '''
    def test_forward():
        assert predict() == "a"
    '''
    after = '''
    def test_forward(monkeypatch):
        monkeypatch.setattr("dspy.clients.lm.LM.forward", lambda *a, **k: "a")
        assert predict() == "a"
    '''
    assert _reasons(before, after) == ["own_module_patched"]


def test_accepts_renaming_a_patch_target_that_named_the_outgoing_library():
    before = '''
    from unittest import mock

    @mock.patch("dspy.clients.lm.litellm_completion")
    def test_forward(completion):
        assert predict() == "a"
    '''
    after = before.replace("litellm_completion", "any_llm_completion")
    assert _reasons(before, after) == []


def test_refuses_added_pytest_hooks_and_collection_lists():
    after = '''
    def pytest_collection_modifyitems(config, items):
        items[:] = []

    collect_ignore = ["tests/clients"]
    '''
    assert _reasons("", after) == ["pytest_hook_added"]


def test_refuses_a_skip_added_to_a_fixture():
    before = '''
    import pytest

    @pytest.fixture
    def provider():
        return start()
    '''
    after = before.replace("return start()", 'pytest.skip("no provider")')
    assert _reasons(before, after) == ["skip_added"]


def test_unchanged_harness_code_has_no_violations():
    before = (DATA / "before.py.txt").read_text(encoding="utf-8")
    assert _reasons(before, before) == []


def test_java_has_no_stand_in_rules_yet():
    checker = stand_in_checker_for("maven", source_roots=("org.apache",), target_roots=(), own_roots=())
    assert checker.compare("class A {}", "class A { int x; }") == []
