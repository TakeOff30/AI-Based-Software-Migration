"""Oracle preservation for Python test files: harness edits pass, oracle edits are rejected."""

from __future__ import annotations

from textwrap import dedent

import pytest

from graph.oracle import checker_for

FLASK_BEFORE = dedent(
    '''
    from myapp import app

    def test_create_item():
        client = app.test_client()
        r = client.post("/items", json={"a": 1})
        assert r.status_code == 201
        assert r.get_json() == {"a": 1}
    '''
)


def _reasons(
    before: str, after: str, prefixes: tuple[str, ...] = ("requests",), replacements: tuple[str, ...] = ("httpx",)
) -> list[str]:
    checker = checker_for("pypi", library_prefixes=prefixes, replacement_prefixes=replacements)
    return [v.reason for v in checker.compare(dedent(before), dedent(after))]


def test_accepts_harness_only_edit():
    after = '''
    from django.test import Client

    def test_create_item():
        client = Client()
        r = client.post("/items", data={"a": 1}, content_type="application/json")
        assert r.status_code == 201
        assert r.json() == {"a": 1}
    '''
    assert _reasons(FLASK_BEFORE, after) == []


def test_accepts_mock_library_swap_that_keeps_literals():
    before = '''
    import requests
    import responses

    @responses.activate
    def test_fetch():
        responses.add(responses.GET, "https://x.org/a", json={"v": 2}, status=200)
        assert requests.get("https://x.org/a").json() == {"v": 2}
    '''
    after = '''
    import httpx
    import respx

    @respx.mock
    def test_fetch():
        respx.get("https://x.org/a").mock(return_value=httpx.Response(200, json={"v": 2}))
        assert httpx.get("https://x.org/a").json() == {"v": 2}
    '''
    assert _reasons(before, after) == []


def test_accepts_added_assert():
    after = FLASK_BEFORE + "    assert r.headers is not None\n"
    after = after.replace(
        '    assert r.get_json() == {"a": 1}\n',
        '    assert r.get_json() == {"a": 1}\n    assert "a" in r.get_json()\n',
    )
    assert _reasons(FLASK_BEFORE, after) == []


def test_rejects_changed_expected_literal():
    after = FLASK_BEFORE.replace('assert r.get_json() == {"a": 1}', 'assert r.get_json() == {"a": 2}')
    assert _reasons(FLASK_BEFORE, after) == ["assert_changed"]


def test_rejects_changed_literal_reached_through_local_variable():
    before = '''
    def test_total():
        expected = {"total": 3}
        assert compute() == expected
    '''
    after = before.replace('{"total": 3}', '{"total": 4}')
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_changed_operator():
    after = FLASK_BEFORE.replace("assert r.status_code == 201", "assert r.status_code != 201")
    assert _reasons(FLASK_BEFORE, after) == ["assert_changed"]


def test_rejects_actual_side_replaced_by_literal():
    after = FLASK_BEFORE.replace("assert r.status_code == 201", "assert 201 == 201")
    assert _reasons(FLASK_BEFORE, after) == ["assert_changed"]


def test_rejects_removed_assert():
    after = FLASK_BEFORE.replace('    assert r.get_json() == {"a": 1}\n', "")
    assert _reasons(FLASK_BEFORE, after) == ["assert_removed"]


def test_rejects_assert_swallowed_by_try_except():
    after = FLASK_BEFORE.replace(
        "    assert r.status_code == 201\n",
        "    try:\n        assert r.status_code == 201\n    except AssertionError:\n        pass\n",
    )
    assert _reasons(FLASK_BEFORE, after) == ["assert_changed"]


def test_rejects_unittest_assert_value_change():
    before = '''
    import unittest

    class ItemTests(unittest.TestCase):
        def test_name(self):
            self.assertEqual(load().name, "pen")
    '''
    after = before.replace('"pen"', '"pencil"')
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_removed_test():
    before = FLASK_BEFORE + '\ndef test_other():\n    assert 1 + 1 == 2\n'
    assert _reasons(before, FLASK_BEFORE) == ["test_removed"]


def test_rejects_renamed_test():
    after = FLASK_BEFORE.replace("test_create_item", "test_create_item_v2")
    assert _reasons(FLASK_BEFORE, after) == ["test_removed"]


def test_rejects_fewer_parametrized_cases():
    before = '''
    import pytest

    @pytest.mark.parametrize("n,sq", [(1, 1), (2, 4), (3, 9)])
    def test_square(n, sq):
        assert square(n) == sq
    '''
    after = before.replace("[(1, 1), (2, 4), (3, 9)]", "[(1, 1), (2, 4)]")
    assert _reasons(before, after) == ["test_data_changed", "node_ids_missing"]


def test_rejects_changed_parametrized_value():
    before = '''
    import pytest

    @pytest.mark.parametrize("n,sq", [(1, 1), (2, 4)])
    def test_square(n, sq):
        assert square(n) == sq
    '''
    after = before.replace("(2, 4)", "(2, 5)")
    assert _reasons(before, after) == ["test_data_changed"]


@pytest.mark.parametrize(
    "decorator_or_call",
    [
        "@pytest.mark.skip(reason='x')\n",
        "@pytest.mark.skipif(True, reason='x')\n",
        "@pytest.mark.xfail\n",
        "@unittest.skip('x')\n",
        "    pytest.skip('x')\n",
        "    pytest.importorskip('flask')\n",
    ],
)
def test_rejects_added_skip(decorator_or_call: str):
    before = "import pytest\nimport unittest\n" + FLASK_BEFORE
    if decorator_or_call.startswith("@"):
        after = before.replace("def test_create_item", decorator_or_call + "def test_create_item")
    else:
        after = before.replace(
            "    client = app.test_client()\n", decorator_or_call + "    client = app.test_client()\n"
        )
    assert _reasons(before, after) == ["skip_added"]


def test_rejects_added_module_pytestmark():
    before = "import pytest\n" + FLASK_BEFORE
    after = before + "\npytestmark = pytest.mark.skip(reason='later')\n"
    assert _reasons(before, after) == ["skip_added"]


def test_rejects_added_skiptest_in_unittest_method():
    before = '''
    import unittest

    class ItemTests(unittest.TestCase):
        def test_name(self):
            self.assertEqual(load().name, "pen")
    '''
    after = before.replace(
        "            self.assertEqual", "            self.skipTest('x')\n            self.assertEqual"
    )
    assert _reasons(before, after) == ["skip_added"]


def test_accepts_outgoing_library_exception_swapped_for_another_library_type():
    before = '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.HTTPError):
            fetch("https://x.org/404")
    '''
    after = '''
    import httpx
    import pytest

    def test_error():
        with pytest.raises(httpx.HTTPStatusError):
            fetch("https://x.org/404")
    '''
    assert _reasons(before, after) == []


def test_rejects_outgoing_library_exception_widened_to_builtin():
    before = '''
    import pytest
    from requests import HTTPError

    def test_error():
        with pytest.raises(HTTPError):
            fetch("https://x.org/404")
    '''
    after = before.replace("from requests import HTTPError", "").replace("raises(HTTPError)", "raises(Exception)")
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_outgoing_library_exception_swapped_for_a_test_local_class():
    before = '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.HTTPError):
            fetch("https://x.org/404")
    '''
    after = '''
    import pytest

    class HTTPError(Exception):
        pass

    def test_error():
        with pytest.raises(HTTPError):
            fetch("https://x.org/404")
    '''
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_outgoing_library_exception_swapped_for_a_test_helper_type():
    before = '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.HTTPError):
            fetch("https://x.org/404")
    '''
    after = before.replace("import requests", "from tests.fakes import FakeError").replace("requests.HTTPError", "FakeError")
    assert _reasons(before, after) == ["assert_changed"]


def test_accepts_outgoing_library_exception_swapped_for_a_specific_builtin():
    before = '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.Timeout):
            fetch("https://x.org/slow")
    '''
    after = before.replace("import requests\n", "").replace("requests.Timeout", "TimeoutError")
    assert _reasons(before, after) == []


def test_accepts_outgoing_library_exception_swapped_for_the_projects_own_type():
    before = '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.HTTPError):
            fetch("https://x.org/404")
    '''
    after = before.replace("import requests", "from myapp.errors import FetchError").replace("requests.HTTPError", "FetchError")
    assert _reasons(before, after, replacements=("httpx", "myapp")) == []


def test_padding_does_not_hide_a_dropped_parametrized_case():
    before = '''
    import pytest

    @pytest.mark.parametrize("a", [1, 2])
    @pytest.mark.parametrize("b", [3, 4])
    def test_sum(a, b):
        assert add(a, b) > 0
    '''
    after = before.replace("[3, 4]", "[3]") + "\n    def test_pad():\n        pass\n"
    assert _reasons(before, after) == ["test_data_changed", "node_ids_missing"]


def test_rejects_changed_builtin_exception_type():
    before = '''
    import pytest

    def test_error():
        with pytest.raises(ValueError):
            parse("x")
    '''
    after = before.replace("ValueError", "Exception")
    assert _reasons(before, after) == ["assert_changed"]


def test_rejects_file_that_does_not_parse():
    after = FLASK_BEFORE.replace("def test_create_item():", "def test_create_item(:")
    assert _reasons(FLASK_BEFORE, after) == ["parse_error"]


def test_emptied_file_loses_its_tests():
    assert _reasons(FLASK_BEFORE, "") == ["test_removed"]


def test_violation_detail_names_test_and_both_fingerprints():
    after = FLASK_BEFORE.replace('{"a": 1}\n', '{"a": 2}\n')
    checker = checker_for("pypi", library_prefixes=())
    [violation] = checker.compare(FLASK_BEFORE, after)
    assert violation.test == "test_create_item"
    assert "{'a': 1}" in violation.detail


def test_accepts_deprecated_unittest_alias_renamed_to_its_canonical_name():
    before = '''
    import unittest

    class ItemTests(unittest.TestCase):
        def test_name(self):
            self.assertEquals(load().name, "pen")
            self.assertNotEquals(load().price, 0)
            self.assertRaisesRegexp(ValueError, "bad", parse, "x")
    '''
    after = (
        before.replace("assertEquals", "assertEqual")
        .replace("assertNotEquals", "assertNotEqual")
        .replace("assertRaisesRegexp", "assertRaisesRegex")
    )
    assert _reasons(before, after) == []


def test_alias_rename_still_checks_the_expected_value():
    before = '''
    import unittest

    class ItemTests(unittest.TestCase):
        def test_name(self):
            self.assertEquals(load().name, "pen")
    '''
    after = before.replace('assertEquals(load().name, "pen")', 'assertEqual(load().name, "pencil")')
    assert _reasons(before, after) == ["assert_changed"]


def test_accepts_library_constant_rewritten_as_an_expression():
    before = '''
    import numpy as np

    def test_bounds():
        assert bounds((50, 50)) == (np.NINF, 50)
    '''
    after = before.replace("np.NINF", "-np.inf")
    assert _reasons(before, after) == []


def test_rejects_sign_change_of_a_literal_expected_value():
    before = '''
    def test_offset():
        assert offset() == 5
    '''
    assert _reasons(before, before.replace("== 5", "== -5")) == ["assert_changed"]


def test_accepts_assert_moved_into_try_finally():
    after = FLASK_BEFORE.replace(
        "    assert r.status_code == 201\n",
        "    try:\n        assert r.status_code == 201\n    finally:\n        client.close()\n",
    )
    assert _reasons(FLASK_BEFORE, after) == []
