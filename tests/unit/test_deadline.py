import time

import pytest

from utils.deadline import DeadlineExceeded, call_with_deadline


def test_fast_call_returns_its_result():
    assert call_with_deadline(lambda: 42, seconds=5) == 42


def test_slow_call_raises_once_the_deadline_passes():
    started = time.monotonic()
    with pytest.raises(DeadlineExceeded, match="0.2s"):
        call_with_deadline(lambda: time.sleep(30), seconds=0.2)
    assert time.monotonic() - started < 5


def test_exceptions_from_the_call_propagate():
    def boom():
        raise ValueError("bad")

    with pytest.raises(ValueError, match="bad"):
        call_with_deadline(boom, seconds=5)
