"""The environment check and the oracle's guard catch a missing target and a faked or leftover library."""

import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SUPPORT = Path(__file__).resolve().parents[1] / "oracle_support"
ENV_SCRIPT = SUPPORT / "case_study_env.py"


def _check(spec: dict) -> dict:
    proc = subprocess.run([sys.executable, "-", json.dumps(spec)], input=ENV_SCRIPT.read_text(), capture_output=True,
                          text=True, check=True)
    return json.loads(proc.stdout)


def test_import_roots_come_from_the_installed_distribution_not_its_name():
    result = _check({"target_distributions": ["pytest"], "source_distributions": [], "source_import_roots": []})

    assert {"pytest", "_pytest"} <= set(result["target_roots"]["pytest"])
    assert result["problems"] == []


def test_a_missing_target_and_a_leftover_source_are_problems():
    result = _check({"target_distributions": ["no-such-dist-xyz"], "source_distributions": ["iniconfig"],
                     "source_import_roots": ["iniconfig"]})

    assert any("no-such-dist-xyz is not installed" in p for p in result["problems"])
    assert any("iniconfig" in p and "still installed" in p for p in result["problems"])
    assert any("iniconfig can still be imported" in p for p in result["problems"])


def _oracle_dir(tmp_path: Path, tests: str) -> Path:
    oracle = tmp_path / "oracle"
    oracle.mkdir()
    for name in ("case_study_env.py", "case_study_oracle_guard.py"):
        shutil.copy(SUPPORT / name, oracle / name)
    (oracle / "guard.json").write_text(json.dumps({
        "target_distributions": ["iniconfig"], "source_distributions": ["no-such-source-xyz"],
        "source_import_roots": ["no_such_source_xyz"],
    }), encoding="utf-8")
    (oracle / "pytest.ini").write_text("[pytest]\npythonpath = .\n", encoding="utf-8")
    (oracle / "conftest.py").write_text('pytest_plugins = ["case_study_oracle_guard"]\n', encoding="utf-8")
    (oracle / "test_oracle.py").write_text(tests, encoding="utf-8")
    return oracle


def _outcomes(oracle: Path) -> dict[str, str]:
    junit = oracle / "out.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-c", str(oracle / "pytest.ini"), f"--rootdir={oracle}",
                    f"--confcutdir={oracle}", "-o", "addopts=", "-p", "no:cacheprovider", f"--junitxml={junit}",
                    str(oracle)], cwd=oracle, capture_output=True, text=True)
    outcomes = {}
    for case in ET.parse(junit).iter("testcase"):
        kinds = {child.tag for child in case}
        outcomes[case.get("name")] = "error" if "error" in kinds else "failed" if "failure" in kinds else "passed"
    return outcomes


def test_the_guard_fails_a_test_that_fakes_the_target_or_loads_the_source(tmp_path: Path):
    oracle = _oracle_dir(tmp_path, '''
import sys
import types


def test_real_library():
    import iniconfig
    assert iniconfig.IniConfig


def test_fake_target():
    sys.modules["iniconfig"] = types.ModuleType("iniconfig")


def test_fake_source():
    sys.modules["no_such_source_xyz"] = types.ModuleType("no_such_source_xyz")
''')

    outcomes = _outcomes(oracle)

    assert outcomes["test_real_library"] == "passed"
    assert outcomes["test_fake_target"] == "error"
    assert outcomes["test_fake_source"] == "error"
