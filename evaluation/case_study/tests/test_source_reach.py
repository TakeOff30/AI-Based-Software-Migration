"""A reference test counts as touching the outgoing library only when the library is within its reach."""

from pathlib import Path

from evaluation.case_study.source_reach import source_touching_tests

PYTHON_FILE = '''
import json
from unittest import mock

import litellm
import pytest
from litellm import ModelResponse

HEADERS = {"a": 1}
REPLY = ModelResponse(choices=[])


def make_reply():
    return REPLY


@pytest.fixture
def lm():
    return litellm.LM("m")


def test_parse():
    assert json.loads("{}") == {} and HEADERS


def test_uses_helper():
    assert make_reply()


def test_uses_fixture(lm):
    assert lm


@mock.patch("litellm.completion")
def test_patched(completion):
    assert completion


@mock.patch("dspy.clients.lm.litellm_completion")
def test_patches_the_glue(completion):
    assert completion


@pytest.mark.parametrize("value", [1, 2])
def test_param(value):
    assert value


class TestPlain:
    def helper(self):
        return 1

    def test_plain(self):
        assert self.helper()


class TestWithSetup:
    def setup_method(self):
        litellm.drop_params = True

    def test_any(self):
        assert True
'''

AUTOUSE_FILE = '''
import litellm
import pytest


@pytest.fixture(autouse=True)
def reset():
    litellm.cache = None


def test_one():
    assert True
'''

JAVA_FILE = '''
package org.example;

import com.alibaba.fastjson.JSON;
import com.alibaba.fastjson.JSONObject;
import org.junit.Assert;
import org.junit.Test;

public class JSONUtilsTest {

    private final JSONObject fixture = JSON.parseObject("{}");

    private String plainJson = "{\\"a\\": 1,}";

    private JSONObject build() {
        return new JSONObject();
    }

    @Test
    public void testParseObject() {
        Assert.assertEquals("1", JSONUtils.parseObject(plainJson).get("a"));
    }

    @Test
    public void testFastjsonDirect() {
        Assert.assertNotNull(JSON.parseObject("{}"));
    }

    @Test
    public void testUsesField() {
        Assert.assertNotNull(fixture);
    }

    @Test
    public void testUsesHelper() {
        Assert.assertNotNull(build());
    }
}
'''

JAVA_SETUP_FILE = '''
import com.alibaba.fastjson.JSON;
import org.junit.Before;
import org.junit.Test;

public class SetupTest {
    private Object parsed;

    @Before
    public void setUp() {
        parsed = JSON.parse("{}");
    }

    @Test
    public void testAnything() {
    }
}
'''


def _write(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")


def test_python_tests_reach_the_library_directly_or_through_file_level_names(tmp_path: Path):
    _write(tmp_path, {"tests/test_lm.py": PYTHON_FILE, "tests/test_other.py": "def test_x():\n    assert True\n"})
    ids = [
        "tests/test_lm.py::test_parse", "tests/test_lm.py::test_uses_helper", "tests/test_lm.py::test_uses_fixture",
        "tests/test_lm.py::test_patched", "tests/test_lm.py::test_param[1]", "tests/test_lm.py::TestPlain::test_plain",
        "tests/test_lm.py::TestWithSetup::test_any", "tests/test_lm.py::test_patches_the_glue",
        "tests/test_other.py::test_x",
    ]

    assert source_touching_tests(tmp_path, ids, ["litellm"], "pypi") == [
        "tests/test_lm.py::TestWithSetup::test_any",
        "tests/test_lm.py::test_patched",
        "tests/test_lm.py::test_patches_the_glue",
        "tests/test_lm.py::test_uses_fixture",
        "tests/test_lm.py::test_uses_helper",
    ]


def test_an_autouse_fixture_that_uses_the_library_reaches_every_test(tmp_path: Path):
    _write(tmp_path, {"tests/test_auto.py": AUTOUSE_FILE})

    assert source_touching_tests(tmp_path, ["tests/test_auto.py::test_one"], ["litellm"], "pypi") == [
        "tests/test_auto.py::test_one"
    ]


def test_an_unparsable_file_counts_every_test_in_it(tmp_path: Path):
    _write(tmp_path, {"tests/test_bad.py": "import litellm\ndef test_a(:\n"})

    assert source_touching_tests(tmp_path, ["tests/test_bad.py::test_a"], ["litellm"], "pypi") == [
        "tests/test_bad.py::test_a"
    ]


def test_a_test_missing_from_its_file_counts_as_touching(tmp_path: Path):
    _write(tmp_path, {"tests/test_lm.py": PYTHON_FILE})

    assert source_touching_tests(tmp_path, ["tests/test_lm.py::test_inherited"], ["litellm"], "pypi") == [
        "tests/test_lm.py::test_inherited"
    ]


def test_java_tests_reach_the_library_through_imports_fields_and_helpers(tmp_path: Path):
    path = "src/test/java/org/example/JSONUtilsTest.java"
    _write(tmp_path, {path: JAVA_FILE})
    ids = [f"{path}::{name}" for name in ("testParseObject", "testFastjsonDirect", "testUsesField", "testUsesHelper")]

    assert source_touching_tests(tmp_path, ids, ["com.alibaba.fastjson"], "maven") == [
        f"{path}::testFastjsonDirect", f"{path}::testUsesField", f"{path}::testUsesHelper",
    ]


def test_a_java_setup_method_that_uses_the_library_reaches_every_test(tmp_path: Path):
    _write(tmp_path, {"SetupTest.java": JAVA_SETUP_FILE})

    assert source_touching_tests(tmp_path, ["SetupTest.java::testAnything"], ["com.alibaba.fastjson"], "maven") == [
        "SetupTest.java::testAnything"
    ]


def test_a_wildcard_import_of_the_library_counts_every_test(tmp_path: Path):
    _write(tmp_path, {"A.java": "import com.alibaba.fastjson.*;\nclass A { @Test void t() {} }\n"})

    assert source_touching_tests(tmp_path, ["A.java::t"], ["com.alibaba.fastjson"], "maven") == ["A.java::t"]


def test_python_follows_conftest_fixtures_and_test_helpers_but_not_production_code(tmp_path: Path):
    _write(tmp_path, {
        "tests/conftest.py": "from tests.utils.server import llm_server  # noqa: F401\n",
        "tests/utils/__init__.py": "",
        "tests/utils/server.py": (
            "import subprocess\n\n\ndef llm_server():\n    subprocess.run(['litellm', '--port', '1'])\n\n\n"
            "def free_port():\n    return 1\n"
        ),
        "tests/clients/test_lm.py": (
            "import dspy\nfrom tests.utils.server import free_port\n\n\n"
            "def test_queries_the_server(llm_server):\n    assert dspy.LM('m')\n\n\n"
            "def test_port():\n    assert free_port()\n\n\n"
            "def test_local_import():\n    from tests.utils.server import llm_server\n    assert llm_server\n"
        ),
        "dspy/__init__.py": "import litellm\n",
    })
    ids = ["tests/clients/test_lm.py::test_queries_the_server", "tests/clients/test_lm.py::test_port",
           "tests/clients/test_lm.py::test_local_import"]

    assert source_touching_tests(tmp_path, ids, ["litellm"], "pypi") == [
        "tests/clients/test_lm.py::test_local_import", "tests/clients/test_lm.py::test_queries_the_server",
    ]
