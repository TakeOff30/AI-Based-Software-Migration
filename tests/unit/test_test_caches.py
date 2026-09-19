"""pytest's last-failed cache must not leak from one test run into the next."""

from pathlib import Path

from tools.execution import clear_test_caches


def test_pytest_caches_under_the_repo_are_removed_but_sources_kept(tmp_path: Path):
    (tmp_path / ".pytest_cache" / "v" / "cache").mkdir(parents=True)
    (tmp_path / ".pytest_cache" / "v" / "cache" / "lastfailed").write_text("{}")
    (tmp_path / "pkg" / ".pytest_cache").mkdir(parents=True)
    (tmp_path / "pkg" / "mod.py").write_text("x = 1\n")
    (tmp_path / ".venv" / ".pytest_cache").mkdir(parents=True)

    removed = clear_test_caches(tmp_path)

    assert not (tmp_path / ".pytest_cache").exists()
    assert not (tmp_path / "pkg" / ".pytest_cache").exists()
    assert (tmp_path / "pkg" / "mod.py").exists()
    # dependency trees are not ours to clean
    assert (tmp_path / ".venv" / ".pytest_cache").exists()
    assert removed == 2


def test_missing_root_is_a_no_op(tmp_path: Path):
    assert clear_test_caches(tmp_path / "nope") == 0
