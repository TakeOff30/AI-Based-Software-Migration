"""The fixer edits a staged copy: it sees its own edits, and every accepted edit reaches the batch."""

from __future__ import annotations

from pathlib import Path

from graph.migrator_findings import build_proposed_patch_batch
from tools.staged_workspace import StagedWorkspace

SOURCE = "import requests\n\n\ndef get(url):\n    return requests.get(url)\n"


def _file(tmp_path: Path) -> Path:
    path = tmp_path / "api.py"
    path.write_text(SOURCE, encoding="utf-8")
    return path


def test_read_file_shows_earlier_edits_and_disk_stays_untouched(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace()

    assert ws.compute_diff(str(path), "import requests", "import httpx")["status"] == "success"

    assert ws.read_file(str(path))["content"].startswith("import httpx\n")
    assert path.read_text(encoding="utf-8") == SOURCE


def test_a_later_edit_builds_on_an_earlier_one_in_the_same_region(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace()
    ws.compute_diff(str(path), "import requests", "import httpx")

    result = ws.compute_diff(str(path), "import httpx\n", "import httpx\nimport oauthlib\n")

    assert result["status"] == "success"
    assert ws.changed_files() == {str(path): "import httpx\nimport oauthlib\n" + SOURCE.split("\n", 1)[1]}


def test_repeating_an_edit_is_reported_as_already_applied(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace()
    ws.compute_diff(str(path), "import requests", "import httpx")

    again = ws.compute_diff(str(path), "import requests", "import httpx")

    assert again["status"] == "error" and again["reason"] == "already_applied"


def test_a_file_whose_edits_were_reverted_is_not_changed(tmp_path):
    path = _file(tmp_path)
    ws = StagedWorkspace()
    ws.compute_diff(str(path), "import requests", "import httpx")
    ws.compute_diff(str(path), "import httpx", "import requests")

    assert ws.changed_files() == {}


def test_the_batch_holds_every_staged_edit_even_when_they_overlap(tmp_path):
    """Before, replaying overlapping edits against disk dropped the whole file."""
    path = _file(tmp_path)
    ws = StagedWorkspace()
    ws.compute_diff(str(path), "import requests", "import httpx")
    ws.compute_diff(str(path), "    return requests.get(url)", "    return httpx.get(url)")
    ws.compute_diff(str(path), "import httpx\n", "import httpx  # migrated\n")

    batch = build_proposed_patch_batch({"staged_files": ws.changed_files()}, wave_id=1)

    assert len(batch.patches) == 1
    diff = batch.patches[0].unified_diff
    assert "+import httpx  # migrated" in diff and "+    return httpx.get(url)" in diff
    assert "-import requests" in diff
