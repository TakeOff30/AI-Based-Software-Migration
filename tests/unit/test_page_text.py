"""A fetched page keeps its main text and its code examples, without the site's menus."""

import pytest

from tools.page_text import meta_refresh_target, page_text, raw_source_url, readable_text

PAGE = """<html><body>
<nav><a href="/">Home</a><a href="/docs">Docs</a></nav>
<header>Site header</header>
<main>
  <h1>Using the Client</h1>
  <p>Sign a request with <code>Client.sign</code>:</p>
  <pre>client = oauthlib.oauth1.Client('key',
    client_secret='secret')
uri, headers, body = client.sign('http://example.com')</pre>
  <table><tr><th>Case</th><th>requests</th></tr></table>
</main>
<footer>Copyright</footer>
<script>var x = 1;</script>
</body></html>"""


def test_the_main_content_is_kept_and_the_menus_are_dropped():
    text = page_text(PAGE)

    assert text.startswith("Using the Client\nSign a request with Client.sign:")
    assert "Home" not in text and "Site header" not in text and "Copyright" not in text and "var x" not in text


def test_a_code_block_keeps_its_lines_and_indentation():
    """The old converter joined code tokens with spaces and stripped every line."""
    text = page_text(PAGE)

    assert "```\nclient = oauthlib.oauth1.Client('key',\n    client_secret='secret')\nuri, headers, body" in text


def test_table_cells_stay_apart():
    assert "Case requests" in page_text(PAGE)


def test_a_page_without_main_falls_back_to_the_body():
    assert page_text("<html><body><nav>menu</nav><p>Body text</p></body></html>") == "Body text"


def test_a_github_file_page_is_read_from_its_raw_source():
    """A GitHub blob page carries the file only inside a script payload; the agent read the menu."""
    assert raw_source_url("https://github.com/requests/requests-oauthlib/blob/master/requests_oauthlib/oauth1_session.py") == (
        "https://raw.githubusercontent.com/requests/requests-oauthlib/master/requests_oauthlib/oauth1_session.py"
    )
    assert raw_source_url("https://github.com/encode/httpx/blob/master/CHANGELOG.md#0281") == (
        "https://raw.githubusercontent.com/encode/httpx/master/CHANGELOG.md"
    )
    assert raw_source_url("https://www.python-httpx.org/advanced/clients/") is None


def test_a_raw_github_file_is_returned_as_is():
    readme = "# any-llm\n\n```python\nfrom any_llm import completion\n```\n"

    assert readable_text("https://raw.githubusercontent.com/mozilla-ai/any-llm/main/README.md", readme, "text/plain") == readme


@pytest.mark.parametrize("content_type", ["application/json", "text/plain; charset=utf-8", "text/markdown", "text/x-rst"])
def test_a_body_that_is_not_html_is_returned_as_is(content_type):
    body = '{"info": {"description": "<p>from any_llm import completion</p>"}}'

    assert readable_text("https://pypi.org/pypi/any-llm-sdk/1.12.1/json", body, content_type) == body


def test_an_html_body_is_cleaned_even_without_a_content_type():
    html = "<html><body><nav>Menu</nav><main><p>from any_llm import completion</p></main></body></html>"

    assert readable_text("https://docs.example/", html, "") == "from any_llm import completion"


def test_a_meta_refresh_names_the_page_to_read_next():
    html = '<html><head><meta http-equiv="Refresh" content="0; url=\'en/stable/\'"></head><body></body></html>'

    assert meta_refresh_target(html, "https://mozilla-ai.github.io/any-llm/") == "https://mozilla-ai.github.io/any-llm/en/stable/"


def test_a_page_without_meta_refresh_has_no_target():
    assert meta_refresh_target("<html><head><title>t</title></head></html>", "https://docs.example/") is None
