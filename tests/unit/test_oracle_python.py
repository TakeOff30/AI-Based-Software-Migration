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

RAISES_HTTP_ERROR = dedent(
    '''
    import pytest
    import requests

    def test_error():
        with pytest.raises(requests.HTTPError):
            fetch("https://x.org/404")
    '''
)

UNITTEST_ALIASES = dedent(
    '''
    import unittest

    class ItemTests(unittest.TestCase):
        def test_name(self):
            self.assertEquals(load().name, "pen")
            self.assertNotEquals(load().price, 0)
            self.assertRaisesRegexp(ValueError, "bad", parse, "x")
    '''
)

PARAMETRIZED_TWICE = dedent(
    '''
    import pytest

    @pytest.mark.parametrize("a", [1, 2])
    @pytest.mark.parametrize("b", [3, 4])
    def test_sum(a, b):
        assert add(a, b) > 0
    '''
)

SKIP_BEFORE = "import pytest\nimport unittest\n" + FLASK_BEFORE


def _reasons(before: str, after: str, replacements: tuple[str, ...] = ("httpx",)) -> list[str]:
    checker = checker_for("pypi", library_prefixes=("requests",), replacement_prefixes=replacements)
    return [v.reason for v in checker.compare(dedent(before), dedent(after))]


@pytest.mark.parametrize(
    ("before", "after", "replacements"),
    [
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace("from myapp import app", "from django.test import Client")
            .replace("app.test_client()", "Client()")
            .replace('json={"a": 1})', 'data={"a": 1}, content_type="application/json")')
            .replace("r.get_json()", "r.json()"),
            ("httpx",),
            id="harness_edit",
        ),
        pytest.param(
            '''
            import requests
            import responses

            @responses.activate
            def test_fetch():
                responses.add(responses.GET, "https://x.org/a", json={"v": 2}, status=200)
                assert requests.get("https://x.org/a").json() == {"v": 2}
            ''',
            '''
            import httpx
            import respx

            @respx.mock
            def test_fetch():
                respx.get("https://x.org/a").mock(return_value=httpx.Response(200, json={"v": 2}))
                assert httpx.get("https://x.org/a").json() == {"v": 2}
            ''',
            ("httpx",),
            id="mock_library_swap_keeping_literals",
        ),
        pytest.param(
            RAISES_HTTP_ERROR,
            RAISES_HTTP_ERROR.replace("import requests", "import httpx").replace("requests.HTTPError", "httpx.HTTPStatusError"),
            ("httpx",),
            id="library_exception_to_replacement_type",
        ),
        pytest.param(
            RAISES_HTTP_ERROR,
            RAISES_HTTP_ERROR.replace("import requests\n", "").replace("requests.HTTPError", "TimeoutError"),
            ("httpx",),
            id="library_exception_to_specific_builtin",
        ),
        pytest.param(
            RAISES_HTTP_ERROR,
            RAISES_HTTP_ERROR.replace("import requests", "from myapp.errors import FetchError").replace(
                "requests.HTTPError", "FetchError"
            ),
            ("httpx", "myapp"),
            id="library_exception_to_projects_own_type",
        ),
        pytest.param(
            UNITTEST_ALIASES,
            UNITTEST_ALIASES.replace("assertEquals", "assertEqual")
            .replace("assertNotEquals", "assertNotEqual")
            .replace("assertRaisesRegexp", "assertRaisesRegex"),
            ("httpx",),
            id="deprecated_unittest_alias_renamed",
        ),
        pytest.param(
            "import numpy as np\n\ndef test_bounds():\n    assert bounds((50, 50)) == (np.NINF, 50)\n",
            "import numpy as np\n\ndef test_bounds():\n    assert bounds((50, 50)) == (-np.inf, 50)\n",
            ("httpx",),
            id="library_constant_as_expression",
        ),
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace(
                "    assert r.status_code == 201\n",
                "    try:\n        assert r.status_code == 201\n    finally:\n        client.close()\n",
            ),
            ("httpx",),
            id="assert_moved_into_try_finally",
        ),
    ],
)
def test_accepts_edits_that_keep_the_oracle(before, after, replacements):
    assert _reasons(before, after, replacements) == []


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace('assert r.get_json() == {"a": 1}', 'assert r.get_json() == {"a": 2}'),
            ["assert_changed"],
            id="changed_expected_literal",
        ),
        pytest.param(
            'def test_total():\n    expected = {"total": 3}\n    assert compute() == expected\n',
            'def test_total():\n    expected = {"total": 4}\n    assert compute() == expected\n',
            ["assert_changed"],
            id="changed_literal_through_local_variable",
        ),
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace("assert r.status_code == 201", "assert 201 == 201"),
            ["assert_changed"],
            id="actual_side_replaced_by_literal",
        ),
        pytest.param(
            "def test_offset():\n    assert offset() == 5\n",
            "def test_offset():\n    assert offset() == -5\n",
            ["assert_changed"],
            id="sign_change_of_expected_literal",
        ),
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace('    assert r.get_json() == {"a": 1}\n', ""),
            ["assert_removed"],
            id="removed_assert",
        ),
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace(
                "    assert r.status_code == 201\n",
                "    try:\n        assert r.status_code == 201\n    except AssertionError:\n        pass\n",
            ),
            ["assert_changed"],
            id="assert_swallowed_by_try_except",
        ),
        pytest.param(
            UNITTEST_ALIASES,
            UNITTEST_ALIASES.replace('assertEquals(load().name, "pen")', 'assertEqual(load().name, "pencil")'),
            ["assert_changed"],
            id="alias_rename_with_changed_value",
        ),
        pytest.param(
            FLASK_BEFORE + "\ndef test_other():\n    assert 1 + 1 == 2\n",
            FLASK_BEFORE,
            ["test_removed"],
            id="removed_test",
        ),
        pytest.param(
            PARAMETRIZED_TWICE,
            PARAMETRIZED_TWICE.replace("[1, 2]", "[1, 5]"),
            ["test_data_changed"],
            id="changed_parametrized_value",
        ),
        pytest.param(
            PARAMETRIZED_TWICE,
            PARAMETRIZED_TWICE.replace("[3, 4]", "[3]") + "\ndef test_pad():\n    pass\n",
            ["test_data_changed", "node_ids_missing"],
            id="dropped_parametrized_case_hidden_by_padding",
        ),
        pytest.param(
            SKIP_BEFORE,
            SKIP_BEFORE.replace("def test_create_item", "@pytest.mark.skipif(True, reason='x')\ndef test_create_item"),
            ["skip_added"],
            id="skip_decorator",
        ),
        pytest.param(
            SKIP_BEFORE,
            SKIP_BEFORE.replace("    client = app.test_client()\n", "    pytest.skip('x')\n    client = app.test_client()\n"),
            ["skip_added"],
            id="skip_call_in_body",
        ),
        pytest.param(
            SKIP_BEFORE,
            SKIP_BEFORE + "\npytestmark = pytest.mark.skip(reason='later')\n",
            ["skip_added"],
            id="module_pytestmark",
        ),
        pytest.param(
            RAISES_HTTP_ERROR,
            RAISES_HTTP_ERROR.replace("requests.HTTPError", "Exception"),
            ["assert_changed"],
            id="library_exception_widened_to_exception",
        ),
        pytest.param(
            RAISES_HTTP_ERROR,
            RAISES_HTTP_ERROR.replace("import requests", "from tests.fakes import FakeError").replace(
                "requests.HTTPError", "FakeError"
            ),
            ["assert_changed"],
            id="library_exception_to_test_helper_type",
        ),
        pytest.param(
            FLASK_BEFORE,
            FLASK_BEFORE.replace("def test_create_item():", "def test_create_item(:"),
            ["parse_error"],
            id="file_does_not_parse",
        ),
    ],
)
def test_rejects_edits_that_weaken_the_oracle(before, after, expected):
    assert _reasons(before, after) == expected
