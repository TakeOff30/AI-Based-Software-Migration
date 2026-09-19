"""Picklable targets for the subprocess-runner tests (spawn needs importable functions)."""

import time


def echo(payload: dict) -> dict:
    return {"echoed": payload}


def sleep_forever(_: dict) -> dict:
    time.sleep(3600)
    return {}


def explode(_: dict) -> dict:
    raise RuntimeError("child failed")


def die_silently(_: dict) -> dict:
    import os

    os._exit(3)
