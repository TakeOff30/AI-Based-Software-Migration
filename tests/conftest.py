"""Pytest hooks shared by all tests under ``tests/``."""

import os


def pytest_configure() -> None:
    # Graph modules build ChatOllama at import time; unit tests use mocks and never
    # call Ollama, but collection still imports those modules.
    os.environ.setdefault("MODEL", "test-model")
