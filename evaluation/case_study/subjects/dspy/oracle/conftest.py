import copy

import pytest

from fake_provider import FakeProvider, start

pytest_plugins = ["case_study_oracle_guard"]


@pytest.fixture(autouse=True)
def clear_settings():
    """The reset dspy's own tests/conftest.py does after each test, which the oracle relied on in tests/oracle."""
    yield
    import dspy
    from dspy.dsp.utils.settings import DEFAULT_CONFIG

    dspy.configure(**copy.deepcopy(DEFAULT_CONFIG), inherit_config=False)


@pytest.fixture
def provider():
    fake = FakeProvider()
    server = start(fake)
    yield fake
    server.shutdown()
    server.server_close()
