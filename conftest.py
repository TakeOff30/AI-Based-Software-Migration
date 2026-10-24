from pathlib import Path

import pytest
from dotenv import dotenv_values

_DOTENV_KEYS = list(dotenv_values(Path(__file__).parent / ".env"))


@pytest.fixture(autouse=True)
def _ignore_developer_dotenv(monkeypatch):
    for key in _DOTENV_KEYS:
        monkeypatch.delenv(key, raising=False)
