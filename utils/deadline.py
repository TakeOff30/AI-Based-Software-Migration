"""Bound a blocking call that offers no timeout of its own.

The search library used by `web_search` blocked for over an hour twice, leaving
the agent's tool executor parked on a futex until the task budget killed the
process. Running the call on a daemon thread and waiting a bounded time returns
control to the pipeline; the stuck thread is abandoned rather than joined.
"""

from __future__ import annotations

import concurrent.futures
from typing import Callable, TypeVar

_T = TypeVar("_T")


class DeadlineExceeded(TimeoutError):
    pass


def call_with_deadline(fn: Callable[[], _T], *, seconds: float) -> _T:
    executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="deadline")
    future = executor.submit(fn)
    try:
        return future.result(timeout=seconds)
    except concurrent.futures.TimeoutError:
        raise DeadlineExceeded(f"call did not return within {seconds}s") from None
    finally:
        # Never wait for a hung worker; a daemon-style abandon is the point.
        executor.shutdown(wait=False, cancel_futures=True)
