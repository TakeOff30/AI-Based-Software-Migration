from pathlib import Path

import pytest
from dotenv import dotenv_values

# main.py and evaluation/case_study/run.py call load_dotenv() at import, so collecting their tests copies .env into os.environ.
_DOTENV_KEYS = list(dotenv_values(Path(__file__).parent / ".env"))


@pytest.fixture(autouse=True)
def _ignore_developer_dotenv(monkeypatch):
    for key in _DOTENV_KEYS:
        monkeypatch.delenv(key, raising=False)
