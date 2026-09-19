from pathlib import Path

import pytest

from utils.source_paths import is_production_source_file, is_test_path


@pytest.mark.parametrize(
    "path, expected",
    [
        ("pkg/module.py", False),
        ("test_client.py", True),
        ("pkg/client_test.py", True),
        ("conftest.py", True),
        ("tests/helpers.py", True),
        ("src/testing/fixtures.py", True),
        ("pkg/contest.py", False),
    ],
)
def test_python_test_paths(path: str, expected: bool) -> None:
    assert is_test_path(path, "pypi") is expected


@pytest.mark.parametrize(
    "path, expected",
    [
        ("src/main/java/com/acme/Client.java", False),
        ("src/test/java/com/acme/ClientTest.java", True),
        ("src/main/java/com/acme/ClientTest.java", True),
        ("src/main/java/com/acme/ClientTests.java", True),
        ("src/main/java/com/acme/ClientIT.java", True),
        ("src/main/java/com/acme/TestUtils.java", True),
        ("src/main/java/com/acme/Contest.java", False),
    ],
)
def test_java_test_paths(path: str, expected: bool) -> None:
    assert is_test_path(path, "maven") is expected


def test_name_only_check_works_for_a_bare_filename() -> None:
    assert is_test_path("FooTest.java", "maven") is True
    assert is_test_path("test_x.py", "pypi") is True


@pytest.mark.parametrize(
    "path, ecosystem, expected",
    [
        (Path("pkg/module.py"), "pypi", True),
        (Path("pkg/module.java"), "pypi", False),
        (Path(".venv/lib/site.py"), "pypi", False),
        (Path("tests/test_x.py"), "pypi", False),
        (Path("src/main/java/A.java"), "maven", True),
        (Path("target/classes/A.java"), "maven", False),
        (Path("src/test/java/ATest.java"), "maven", False),
        (Path("src/main/java/A.py"), "maven", False),
    ],
)
def test_production_source_file(path: Path, ecosystem: str, expected: bool) -> None:
    assert is_production_source_file(path, ecosystem) is expected
