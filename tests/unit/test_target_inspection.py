"""The target library is read from the environment the tests run in: import roots, public surface, files."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.target_inspection import DockerImage, LocalInterpreter, inspect_target_libraries


def _make_distribution(site: Path) -> None:
    """A distribution `any-llm-sdk` whose import root is `any_llm`, installed with a RECORD."""
    package = site / "any_llm"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "from any_llm.api import completion\n"
        "from any_llm.exceptions import ProviderError\n"
        "class AnyLLM:\n"
        "    @classmethod\n"
        "    def create(cls, provider: str, api_key: str | None = None):\n"
        "        return cls()\n",
        encoding="utf-8",
    )
    (package / "api.py").write_text(
        "def completion(model: str, messages: list, *, provider: str | None = None, **kwargs):\n    return None\n",
        encoding="utf-8",
    )
    (package / "exceptions.py").write_text("class ProviderError(Exception):\n    pass\n", encoding="utf-8")
    info = site / "any_llm_sdk-1.12.1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: any-llm-sdk\nVersion: 1.12.1\n", encoding="utf-8")
    (info / "RECORD").write_text(
        "any_llm/__init__.py,,\nany_llm/api.py,,\nany_llm/exceptions.py,,\n"
        "any_llm_sdk-1.12.1.dist-info/METADATA,,\nany_llm_sdk-1.12.1.dist-info/RECORD,,\n",
        encoding="utf-8",
    )


@pytest.fixture
def environment(tmp_path, monkeypatch) -> LocalInterpreter:
    site = tmp_path / "site"
    _make_distribution(site)
    monkeypatch.setenv("PYTHONPATH", str(site))
    return LocalInterpreter(sys.executable)


def test_the_import_root_comes_from_the_installed_distribution_not_the_name(environment, tmp_path):
    inspection = inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1"}, tmp_path / "work")

    [surface] = inspection.surfaces
    assert surface.import_roots == ["any_llm"]
    assert surface.installed_version == "1.12.1"


def test_the_surface_lists_functions_with_signatures_classes_and_exceptions(environment, tmp_path):
    [surface] = inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1"}, tmp_path / "work").surfaces

    assert surface.kinds["any_llm"] == "module"
    assert surface.kinds["any_llm.completion"] == "function"
    assert surface.signatures["any_llm.completion"].startswith("(model: str, messages: list, *, provider")
    assert surface.kinds["any_llm.AnyLLM"] == "class"
    assert surface.kinds["any_llm.AnyLLM.create"] == "function"
    assert surface.kinds["any_llm.ProviderError"] == "exception"


def test_the_distribution_files_are_copied_out_for_reading(environment, tmp_path):
    inspection = inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1"}, tmp_path / "work")

    assert (inspection.packages_dir / "any_llm" / "api.py").read_text(encoding="utf-8").startswith("def completion")
    assert (inspection.packages_dir / "any_llm_sdk-1.12.1.dist-info" / "METADATA").is_file()


def test_a_target_that_is_not_installed_is_reported(environment, tmp_path):
    inspection = inspect_target_libraries(environment, {"any-llm-sdk": "1.12.1", "no-such-sdk": "1.0"}, tmp_path / "work")

    assert [s.distribution for s in inspection.surfaces] == ["any-llm-sdk"]
    assert inspection.missing == ["no-such-sdk"]
    assert "any-llm-sdk" in inspection.installed and "no-such-sdk" not in inspection.installed


def test_a_failing_environment_is_an_error_not_an_exception(tmp_path):
    inspection = inspect_target_libraries(LocalInterpreter("/nonexistent/python"), {"any-llm-sdk": "1.12.1"}, tmp_path / "work")

    assert inspection.surfaces == [] and inspection.error


def test_the_image_runs_without_network_as_the_current_user_with_the_workdir_mounted(tmp_path):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, "", "no such image")

    DockerImage("case_study_dspy", runner=runner).run(tmp_path, "inspect_targets.py", ["any-llm-sdk"], timeout=60)

    [command] = calls
    assert command[:3] == ["docker", "run", "--rm"]
    assert "--network" in command and command[command.index("--network") + 1] == "none"
    assert f"{tmp_path}:/inspect" in command
    assert command[-4:] == ["case_study_dspy", "/inspect/inspect_targets.py", "/inspect", "any-llm-sdk"]


def test_a_maven_subject_is_inspected_in_its_image_with_its_tree_read_only(tmp_path):
    from tools.target_inspection import MavenImage, environment_for, inspect_target_libraries

    tree = tmp_path / "tree"
    tree.mkdir()
    workdir = tmp_path / "inspect"
    commands = []

    def fake_docker(command, **kwargs):
        commands.append(command)
        (workdir / "found.txt").write_text("com.fasterxml.jackson.core:jackson-databind=2.9.8\n")
        (workdir / "javap_com.fasterxml.jackson.core_jackson-databind.txt").write_text(
            "public class com.fasterxml.jackson.databind.ObjectMapper {\n  public com.fasterxml.jackson.databind.ObjectMapper();\n}\n")
        (workdir / "packages" / "com").mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, "", "")

    environment = MavenImage("case_study_s", tree, ("core",), runner=fake_docker)
    inspection = inspect_target_libraries(environment, {"com.fasterxml.jackson.core:jackson-databind": None}, workdir)

    [surface] = inspection.surfaces
    assert (surface.installed_version, surface.import_roots) == ("2.9.8", ["com.fasterxml.jackson.databind"])
    assert inspection.packages_dir == workdir / "packages" and not inspection.error
    command = commands[0]
    assert f"{tree.resolve()}:/tree:ro" in command and "none" not in command
    assert command[-2:] == ["core", "com.fasterxml.jackson.core:jackson-databind="]


def _stub(bin_dir, name, body):
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)


def test_the_maven_view_holds_the_sources_of_the_targets_sibling_artifacts(tmp_path):
    # Jackson's ALLOW_TRAILING_COMMA lives in jackson-core, not in the requested jackson-databind (pilot 3 grep found nothing).
    from tools.target_inspection import MAVEN_SCRIPT, _MAVEN_SCRIPT

    workdir, bin_dir = tmp_path / "inspect", tmp_path / "bin"
    workdir.mkdir()
    bin_dir.mkdir()
    (workdir / MAVEN_SCRIPT).write_text(_MAVEN_SCRIPT)
    tree = (
        "org.apache.dolphinscheduler:dolphinscheduler-common:jar:1.3.0\n"
        "+- com.fasterxml.jackson.core:jackson-databind:jar:2.9.8:compile\n"
        "|  +- com.fasterxml.jackson.core:jackson-annotations:jar:2.9.0:compile\n"
        "|  \\\\- com.fasterxml.jackson.core:jackson-core:jar:2.9.8:compile\n"
        "+- com.fasterxml.jackson.datatype:jackson-datatype-jsr310:jar:2.9.8:compile\n"
        "+- com.google.errorprone:error_prone_annotations:jar:2.48.0:compile\n"
        "\\\\- com.fasterxml.jackson.core:jackson-test-helpers:jar:2.9.8:test\n"
    )
    _stub(bin_dir, "mvn", f"""
echo "$*" >> {workdir}/mvn_calls.txt
for arg in "$@"; do case $arg in
  -DoutputFile=*) printf '{tree}' > "${{arg#-DoutputFile=}}" ;;
  -Dartifact=*) artifact=${{arg#-Dartifact=}} ;;
  -DoutputDirectory=*) mkdir -p "${{arg#-DoutputDirectory=}}" && touch "${{arg#-DoutputDirectory=}}/$(echo "$artifact" | tr : _).jar" ;;
esac; done
""")
    _stub(bin_dir, "jar", 'case $1 in xf) mkdir -p src && touch "src/$(basename "$2")";; tf) echo com/x/A.class;; esac\n')
    _stub(bin_dir, "javap", "echo 'public class com.x.A {'; echo '}'\n")

    subprocess.run(
        ["sh", str(workdir / MAVEN_SCRIPT), "", "com.fasterxml.jackson.core:jackson-databind="],
        cwd=tmp_path, env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}, check=True,
    )

    unpacked = sorted(p.name for p in (workdir / "packages" / "src").iterdir())
    assert unpacked == [
        "com.fasterxml.jackson.core_jackson-annotations_2.9.0_jar_sources.jar",
        "com.fasterxml.jackson.core_jackson-core_2.9.8_jar_sources.jar",
        "com.fasterxml.jackson.core_jackson-databind_2.9.8_jar_sources.jar",
    ]
    assert (workdir / "found.txt").read_text() == "com.fasterxml.jackson.core:jackson-databind=2.9.8\n"
