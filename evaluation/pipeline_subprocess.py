"""Run one benchmark task's pipeline in a child process with a hard deadline.

A single LLM call can hang indefinitely (observed: the migrator agent parked on a
half-closed provider connection for 100 minutes with the client timeout never
firing). A campaign of 100 tasks cannot depend on that never happening, so each
task runs in a fresh ``spawn`` process and is killed when its budget runs out.
"""

from __future__ import annotations

import multiprocessing as mp
import os
from typing import Any, Callable

TASK_TIMEOUT_ENV = "BENCH_TASK_TIMEOUT_SECONDS"
DEFAULT_TASK_TIMEOUT_SECONDS = 3600


class TaskTimeout(TimeoutError):
    """The child did not finish within its budget and was killed."""


def task_timeout_seconds() -> int:
    return int(os.environ.get(TASK_TIMEOUT_ENV) or DEFAULT_TASK_TIMEOUT_SECONDS)


def _child_main(target: Callable[[Any], Any], payload: Any, conn) -> None:
    try:
        conn.send(("ok", target(payload)))
    except BaseException as exc:  # noqa: BLE001 - the parent re-raises it
        conn.send(("error", f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


def run_in_subprocess(target: Callable[[Any], Any], payload: Any, *, timeout_seconds: int) -> Any:
    """Call ``target(payload)`` in a spawned process; return its result or raise.

    ``target`` must be importable (module-level) and ``payload``/result picklable.
    """
    ctx = mp.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_child_main, args=(target, payload, child_conn), daemon=False)
    proc.start()
    child_conn.close()

    if not parent_conn.poll(timeout_seconds):
        proc.kill()
        proc.join()
        raise TaskTimeout(f"task exceeded its budget of {timeout_seconds}s and was killed")

    try:
        status, value = parent_conn.recv()
    except EOFError:
        proc.join()
        raise RuntimeError(
            f"pipeline child exited with code {proc.exitcode} without returning a result"
        ) from None
    proc.join()
    if status == "error":
        raise RuntimeError(value)
    return value


def run_pipeline_payload(spec_json: dict) -> dict:
    """Child entry point: build the spec, run the pipeline, ship the outcome as JSON."""
    from main import run_pipeline
    from models import MigrationSpec

    outcome = run_pipeline(MigrationSpec.model_validate(spec_json))
    return outcome.model_dump(mode="json")
