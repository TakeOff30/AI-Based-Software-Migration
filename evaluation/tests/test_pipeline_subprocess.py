import pytest

from evaluation.pipeline_subprocess import TaskTimeout, run_in_subprocess
from evaluation.tests import _subprocess_targets as targets


def test_result_of_the_child_is_returned_to_the_parent():
    assert run_in_subprocess(targets.echo, {"a": 1}, timeout_seconds=60) == {"echoed": {"a": 1}}


def test_child_exceeding_the_timeout_is_killed_and_reported():
    with pytest.raises(TaskTimeout, match="2s"):
        run_in_subprocess(targets.sleep_forever, {}, timeout_seconds=2)


def test_child_exception_is_re_raised_with_its_message():
    with pytest.raises(RuntimeError, match="child failed"):
        run_in_subprocess(targets.explode, {}, timeout_seconds=60)


def test_child_dying_without_a_result_is_reported_immediately():
    import time

    started = time.monotonic()
    with pytest.raises(RuntimeError, match="exited"):
        run_in_subprocess(targets.die_silently, {}, timeout_seconds=600)
    assert time.monotonic() - started < 60
