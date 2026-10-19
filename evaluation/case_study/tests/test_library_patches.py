"""Production code that writes onto the target library's module is listed, whatever the run's verdict."""

from pathlib import Path

from evaluation.case_study.measure import LibraryPatch, target_library_patches
from evaluation.case_study.scoring import score_run


def _trees(tmp_path: Path, files: dict[str, str], before: dict[str, str] | None = None) -> tuple[Path, Path]:
    source, target = tmp_path / "source", tmp_path / "target"
    for root, content in ((source, before or {}), (target, files)):
        root.mkdir()
        for rel, text in content.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    return source, target


def _targets(patches: list[LibraryPatch]) -> list[tuple[str, int, str, str]]:
    return [(p.file, p.line, p.target, p.kind) for p in patches]


def test_the_gemini_cli_compat_shim_is_listed(tmp_path):
    """pilot-cli-dspy-2: dspy/clients/any_llm_compat.py assigned litellm's names onto any_llm at import."""
    shim = (
        "import any_llm\n"
        "_orig = any_llm.completion\n"
        "def wrapped(*a, **k):\n    return _orig(*a, **k)\n"
        "any_llm.completion = wrapped\n"
        "any_llm.ContextWindowExceededError = any_llm.exceptions.ContextLengthExceededError\n"
    )
    source, target = _trees(tmp_path, {"dspy/clients/any_llm_compat.py": shim})

    patches = target_library_patches(source, target, ["dspy"], ["any_llm"])

    assert _targets(patches) == [
        ("dspy/clients/any_llm_compat.py", 5, "any_llm.completion", "attribute"),
        ("dspy/clients/any_llm_compat.py", 6, "any_llm.ContextWindowExceededError", "attribute"),
    ]


def test_aliases_submodules_setattr_and_sys_modules_are_listed(tmp_path):
    code = (
        "import sys\nimport any_llm as al\nfrom any_llm import exceptions\nimport any_llm.types.completion as tc\n"
        "al.cache = None\n"
        "exceptions.Timeout = TimeoutError\n"
        "tc.Choice.extra = 1\n"
        "setattr(al, 'telemetry', False)\n"
        "sys.modules['any_llm.compat'] = object()\n"
        "al.counter += 1\n"
    )
    source, target = _trees(tmp_path, {"pkg/a.py": code})

    assert _targets(target_library_patches(source, target, ["pkg"], ["any_llm"])) == [
        ("pkg/a.py", 5, "any_llm.cache", "attribute"),
        ("pkg/a.py", 6, "any_llm.exceptions.Timeout", "attribute"),
        ("pkg/a.py", 7, "any_llm.types.completion.Choice.extra", "attribute"),
        ("pkg/a.py", 8, "any_llm.telemetry", "setattr"),
        ("pkg/a.py", 9, "sys.modules['any_llm.compat']", "sys_modules"),
        ("pkg/a.py", 10, "any_llm.counter", "attribute"),
    ]


def test_reads_calls_other_libraries_and_local_objects_are_not_patches(tmp_path):
    code = (
        "import any_llm\nimport openai\n"
        "client = any_llm.AnyLLM.create('openai')\n"
        "client.timeout = 5\n"
        "openai.api_key = 'k'\n"
        "result = any_llm.completion(model='m', messages=[])\n"
        "result.extra = 1\n"
    )
    source, target = _trees(tmp_path, {"pkg/a.py": code})

    assert target_library_patches(source, target, ["pkg"], ["any_llm"]) == []


def test_tests_out_of_scope_files_and_patches_already_there_are_left_out(tmp_path):
    patch = "import any_llm\nany_llm.cache = None\n"
    source, target = _trees(
        tmp_path,
        {"pkg/old.py": patch, "pkg/tests/test_a.py": patch, "tests/conftest.py": patch, "other/b.py": patch},
        before={"pkg/old.py": patch},
    )

    assert target_library_patches(source, target, ["pkg"], ["any_llm"]) == []


def test_a_file_that_no_longer_parses_is_skipped(tmp_path):
    source, target = _trees(tmp_path, {"pkg/a.py": "import any_llm\nany_llm.x = (\n"})

    assert target_library_patches(source, target, ["pkg"], ["any_llm"]) == []


def _score(**kwargs):
    return score_run(
        ecosystem="pypi", migration_type="substitution", required_rows=[], residual_rows=[], manifest_rows=[],
        diff_text="", full_suite_pass=True, baseline_output="", final_output="1 passed in 1s",
        twin_versions={}, upgraded={}, **kwargs,
    )


def test_patches_keep_success_but_block_landed():
    patch = LibraryPatch(file="dspy/clients/any_llm_compat.py", line=5, target="any_llm.completion", kind="attribute")

    clean, patched = _score(), _score(target_library_patches=[patch])

    assert clean.target_library_patched is False and clean.target_library_patches == []
    assert patched.target_library_patched is True and patched.target_library_patches == [patch]
    assert patched.success == clean.success is True
    assert clean.landed is True and patched.landed is False


def test_a_java_class_put_in_the_target_library_package_is_listed(tmp_path):
    """Java cannot reassign a library's members; it can add or shadow classes in the library's package."""
    shadow = "/* gson */\npackage com.google.gson.internal;\n\npublic final class $Gson$Types {}\n"
    own = "package org.apache.dolphinscheduler.common.utils;\n\nimport com.google.gson.Gson;\npublic class JSONUtils {}\n"
    source, target = _trees(tmp_path, {
        "dolphinscheduler-common/src/main/java/com/google/gson/internal/$Gson$Types.java": shadow,
        "dolphinscheduler-common/src/main/java/org/apache/dolphinscheduler/common/utils/JSONUtils.java": own,
        "dolphinscheduler-common/src/test/java/com/google/gson/FakeGson.java": "package com.google.gson;\nclass FakeGson {}\n",
    })

    patches = target_library_patches(source, target, ["dolphinscheduler-common"], ["com.google.gson"], ecosystem="maven")

    assert _targets(patches) == [(
        "dolphinscheduler-common/src/main/java/com/google/gson/internal/$Gson$Types.java", 2,
        "com.google.gson.internal.$Gson$Types", "package",
    )]


def test_a_java_package_that_only_shares_a_prefix_is_not_the_library(tmp_path):
    source, target = _trees(tmp_path, {"m/src/main/java/com/google/gsonx/A.java": "package com.google.gsonx;\nclass A {}\n"})

    assert target_library_patches(source, target, ["m"], ["com.google.gson"], ecosystem="maven") == []
