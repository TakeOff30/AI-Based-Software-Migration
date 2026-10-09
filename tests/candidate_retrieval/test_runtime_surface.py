"""Runtime API surface: import the package in a scratch venv and walk `dir()`."""

import json
import subprocess
import sys
from pathlib import Path

from datetime import date

from candidate_retrieval.services.runtime_surface import (
    INTROSPECT_SCRIPT,
    PyPIRuntimeSurface,
    preferred_pythons,
)
from candidate_retrieval.snapshot import SnapshotMode, SnapshotStore

FAKE_PACKAGE = {
    "fakelib/__init__.py": (
        "from ._impl import Frame, read_table\n"
        "from . import sub\n"
        "__all__ = [name for name in dir() if not name.startswith('_')]  # dynamic\n"
        "CONSTANT = 3\n"
    ),
    "fakelib/_impl.py": (
        "def read_table(source):\n    return source\n\n"
        "class Frame:\n    def filter(self, p):\n        return self\n    _hidden = 1\n"
    ),
    "fakelib/sub/__init__.py": "def helper():\n    return 1\n",
    "fakelib/tests/__init__.py": "raise RuntimeError('tests must not be imported')\n",
}


def install_fake(site: Path) -> None:
    for relative, source in FAKE_PACKAGE.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")


def test_introspection_sees_dynamic_reexports_class_members_and_skips_tests(tmp_path):
    site = tmp_path / "site"
    install_fake(site)
    out = tmp_path / "surface.json"

    subprocess.run(
        [sys.executable, "-c", INTROSPECT_SCRIPT, "fakelib", "fakelib", str(out)],
        check=True, env={"PYTHONPATH": str(site), "PATH": ""}, capture_output=True,
    )
    surface = json.loads(out.read_text())
    names = set(surface["names"])

    assert {"fakelib.read_table", "fakelib.Frame", "fakelib.Frame.filter", "fakelib.CONSTANT",
            "fakelib.sub", "fakelib.sub.helper"} <= names
    assert "fakelib.Frame._hidden" not in names
    assert not any(name.startswith("fakelib.tests") for name in names)
    assert surface["params"]["fakelib.read_table"] == [["source", "POSITIONAL_OR_KEYWORD", False]]
    assert surface["params"]["fakelib.Frame.filter"] == [
        ["self", "POSITIONAL_OR_KEYWORD", False], ["p", "POSITIONAL_OR_KEYWORD", False],
    ]
    assert "fakelib.CONSTANT" not in surface["params"]


def test_falls_back_to_an_older_python_and_records_the_result(tmp_path):
    attempts: list[str] = []

    def fake_run(cmd, **_):
        if cmd[:2] == ["uv", "venv"]:
            attempts.append(cmd[3])
            if cmd[3] == "3.12":
                raise subprocess.CalledProcessError(1, cmd, stderr="no wheel for 3.12")
            Path(cmd[-1], "bin").mkdir(parents=True)
            return subprocess.CompletedProcess(cmd, 0)
        if cmd[:3] == ["uv", "pip", "install"]:
            return subprocess.CompletedProcess(cmd, 0)
        Path(cmd[-1]).write_text(json.dumps(
            {"names": ["oldlib.thing"], "params": {"oldlib.thing": [["x", "POSITIONAL_OR_KEYWORD", False]]}}
        ))
        return subprocess.CompletedProcess(cmd, 0)

    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.RECORD)
    surface = PyPIRuntimeSurface(
        store, pythons=("3.12", "3.9"), runner=fake_run, release_date=lambda p, v: None
    )

    assert surface.paths("oldlib", "1.0") == {"oldlib.thing"}
    assert attempts == ["3.12", "3.9"]
    # Later calls are served from the snapshot: no new venv.
    assert surface.paths("oldlib", "1.0") == {"oldlib.thing"}
    assert surface.params("oldlib", "1.0") == {"oldlib.thing": [["x", "POSITIONAL_OR_KEYWORD", False]]}
    assert attempts == ["3.12", "3.9"]


def test_pypi_surfaces_are_recorded_under_a_new_key_so_name_only_recordings_are_rebuilt(tmp_path):
    from candidate_retrieval.services import runtime_surface

    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.RECORD)
    store.fetch(runtime_surface.STDLIB_SOURCE, "pypi/oldlib@1.0", lambda: ["oldlib.stale"])

    def fake_run(cmd, **_):
        if cmd[:2] == ["uv", "venv"]:
            Path(cmd[-1], "bin").mkdir(parents=True)
        elif cmd[:3] != ["uv", "pip", "install"]:
            Path(cmd[-1]).write_text(json.dumps({"names": ["oldlib.fresh"], "params": {}}))
        return subprocess.CompletedProcess(cmd, 0)

    surface = PyPIRuntimeSurface(store, pythons=("3.12",), runner=fake_run, release_date=lambda p, v: None)

    assert runtime_surface.PYPI_SOURCE != runtime_surface.STDLIB_SOURCE
    assert surface.paths("oldlib", "1.0") == {"oldlib.fresh"}


def test_unextractable_surface_is_none_and_is_not_recorded(tmp_path):
    def failing_run(cmd, **_):
        raise subprocess.CalledProcessError(1, cmd, stderr="boom")

    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.RECORD)
    surface = PyPIRuntimeSurface(
        store, pythons=("3.12",), runner=failing_run, release_date=lambda p, v: None
    )
    assert surface.paths("x", "1") is None
    # A failure is retried next time instead of being served back as an empty surface.
    assert not list(tmp_path.rglob("*.json"))


def test_dependencies_are_pinned_to_the_release_date_before_falling_back_to_latest(tmp_path):
    installs: list[list[str]] = []

    def fake_run(cmd, **_):
        if cmd[:2] == ["uv", "venv"]:
            Path(cmd[-1], "bin").mkdir(parents=True)
        elif cmd[:3] == ["uv", "pip", "install"]:
            installs.append(cmd)
        else:
            # The contemporaneous install imports nothing; the latest-deps one works.
            names = ["old.thing"] if len(installs) == 2 else []
            Path(cmd[-1]).write_text(json.dumps({"names": names, "params": {}}))
        return subprocess.CompletedProcess(cmd, 0)

    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.LIVE)
    surface = PyPIRuntimeSurface(
        store, pythons=("3.12",), runner=fake_run, release_date=lambda p, v: date(2020, 5, 1)
    )

    assert surface.paths("old", "1.0") == {"old.thing"}
    assert "--exclude-newer" in installs[0] and "2020-05-02" in installs[0]
    assert "--exclude-newer" not in installs[1]


def test_the_migration_interpreter_is_tried_first():
    assert preferred_pythons("3.9", ("3.12", "3.9", "3.8")) == ("3.9", "3.12", "3.8")
    assert preferred_pythons(None, ("3.12", "3.9")) == ("3.12", "3.9")


def test_stdlib_introspection_walks_the_listed_modules_only(tmp_path):
    from candidate_retrieval.services.runtime_surface import STDLIB_INTROSPECT_SCRIPT

    modules = tmp_path / "modules.json"
    modules.write_text(json.dumps(["collections", "json", "no_such_module_xyz"]))
    out = tmp_path / "surface.json"

    subprocess.run(
        [sys.executable, "-c", STDLIB_INTROSPECT_SCRIPT, str(modules), str(out)],
        check=True, capture_output=True,
    )
    names = set(json.loads(out.read_text())["names"])

    assert {"collections.OrderedDict", "collections.abc.Mapping", "json.loads"} <= names
    assert not any(name.startswith("os.") for name in names)


def stdlib_surface(tmp_path, runner, fallbacks=("3.12", "3.9", "3.8")):
    from candidate_retrieval.services.runtime_surface import PythonStdlibSurface

    store = SnapshotStore(root=tmp_path, snapshot_id="s", mode=SnapshotMode.RECORD)
    return PythonStdlibSurface(
        store, fallback_pythons=fallbacks, runner=runner, module_names=lambda: ["collections"]
    )


def fake_uv(installable: set[str], names: list[str], attempts: list[str]):
    def run(cmd, **_):
        if cmd[:3] == ["uv", "python", "install"]:
            attempts.append(cmd[-1])
            if cmd[-1] not in installable:
                raise subprocess.CalledProcessError(1, cmd, stderr="No download found")
            return subprocess.CompletedProcess(cmd, 0)
        if cmd[:3] == ["uv", "python", "find"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"/pythons/{cmd[-1]}/bin/python\n")
        Path(cmd[-1]).write_text(json.dumps({"names": names, "params": {}}))
        return subprocess.CompletedProcess(cmd, 0)
    return run


def test_stdlib_surface_uses_the_requested_interpreter_when_uv_provides_it(tmp_path):
    attempts: list[str] = []
    surface = stdlib_surface(tmp_path, fake_uv({"3.12.11"}, ["collections.abc.Mapping"], attempts))

    assert surface.paths("3.12.11") == {"collections.abc.Mapping"}
    assert attempts == ["3.12.11"]
    assert surface.paths("3.12.11") == {"collections.abc.Mapping"}  # served from the store
    assert attempts == ["3.12.11"]


def test_uninstallable_old_python_is_judged_through_the_oldest_newer_fallback(tmp_path):
    # uv has no 3.6 or 3.7 builds: 3.6.4 -> try 3.6.4, 3.6, then 3.8 (oldest fallback).
    attempts: list[str] = []
    surface = stdlib_surface(tmp_path, fake_uv({"3.8"}, ["collections.Mapping"], attempts))

    assert surface.candidates("3.6.4") == ["3.6.4", "3.6", "3.8", "3.9", "3.12"]
    assert surface.paths("3.6.4") == {"collections.Mapping"}
    assert attempts == ["3.6.4", "3.6", "3.8"]


def test_a_recent_uninstallable_python_is_not_replaced_by_a_newer_one(tmp_path):
    # 3.12.99 does not exist; judging 3.12 code through 3.13 could invent removals.
    attempts: list[str] = []
    surface = stdlib_surface(tmp_path, fake_uv(set(), [], attempts), fallbacks=("3.13", "3.12"))

    assert surface.candidates("3.12.99") == ["3.12.99", "3.12"]
    assert surface.paths("3.12.99") is None
    assert not list(tmp_path.rglob("*.json"))
