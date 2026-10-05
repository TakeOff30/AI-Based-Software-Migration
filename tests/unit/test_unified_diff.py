"""Source line numbers a unified diff changes, read from its hunk headers."""

from utils.unified_diff import changed_source_lines

DIFF = (
    "--- a/x.py\n"
    "+++ b/x.py\n"
    "@@ -3,4 +3,4 @@\n"
    ' """\n'
    " \n"
    "-from django.conf.urls import url\n"
    "+from django.urls import re_path\n"
    " from django.conf import settings\n"
    "@@ -40,3 +40,5 @@\n"
    " a\n"
    "+inserted\n"
    "+inserted\n"
    " b\n"
    "-c\n"
    "+d\n"
)


def test_removed_lines_and_insertion_points_are_reported_as_source_lines():
    # Hunk 1 removes source line 5; hunk 2 inserts after line 40 (point 41) and
    # replaces line 42.
    assert changed_source_lines(DIFF) == {5, 41, 42}


def test_context_only_and_empty_diffs_change_nothing():
    assert changed_source_lines("") == set()
    assert changed_source_lines("--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n a\n b\n") == set()


def test_a_diff_applies_back_onto_its_source():
    import difflib

    from utils.unified_diff import apply_unified_diff

    source = "".join(f"line {i}\n" for i in range(1, 40))
    target = source.replace("line 3\n", "line three\n").replace("line 30\n", "").replace("line 39\n", "line 39\nadded\n")
    diff = "".join(difflib.unified_diff(source.splitlines(True), target.splitlines(True), "a/f.py", "b/f.py"))

    assert apply_unified_diff(source, diff) == target
    assert apply_unified_diff(source.replace("line 30\n", "other\n"), diff) is None
