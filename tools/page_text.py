"""Readable text of a fetched web page, for agents that read documentation."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

_NOISE = ["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg", "button"]
_BLOCKS = ["p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "div", "tr", "br", "dt", "dd", "blockquote", "section", "table"]
_CELLS = ["td", "th"]
_CODE_MARK = "\x00code{}\x00"
_CODE_REF = re.compile("\x00code(\\d+)\x00")
_GITHUB_BLOB = re.compile(r"^/([^/]+)/([^/]+)/blob/(.+)$")


def page_text(html: str) -> str:
    """The page's main content as text; each `<pre>` block kept verbatim as a fenced block.

    ```
    drop menus, headers, footers, scripts
    root = <main> | <article> | [role=main] | <body>
    take every <pre> out, put a numbered mark in its place
    one line per block element, whitespace collapsed inside a line
    put the code back between ``` fences
    ```
    Code goes out first because collapsing whitespace would join its lines and drop indentation.
    """
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(_NOISE):
        tag.decompose()
    root = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"}) or soup.body or soup
    code_blocks: list[str] = []
    for pre in root.find_all("pre"):
        code_blocks.append(pre.get_text().strip("\n"))
        pre.replace_with(soup.new_string("\n" + _CODE_MARK.format(len(code_blocks) - 1) + "\n"))
    for tag in root.find_all(_BLOCKS):
        tag.insert_before("\n")
    for tag in root.find_all(_CELLS):
        tag.insert_before(" ")
    lines = (" ".join(line.split()) for line in root.get_text().splitlines())
    text = "\n".join(line for line in lines if line)
    return _CODE_REF.sub(lambda match: "```\n" + code_blocks[int(match.group(1))] + "\n```", text)


def raw_source_url(url: str) -> str | None:
    """The raw file behind a GitHub file page, or None for any other page."""
    parts = urlsplit(url)
    if parts.netloc.lower() != "github.com":
        return None
    match = _GITHUB_BLOB.match(parts.path)
    if match is None:
        return None
    owner, repo, ref_and_path = match.groups()
    return f"https://raw.githubusercontent.com/{owner}/{repo}/{ref_and_path}"


_NOT_HTML_HOSTS = frozenset({"raw.githubusercontent.com"})
_HTML_START = re.compile(r"^\s*(?:<!doctype html|<html|<head|<body)", re.IGNORECASE)
_REFRESH_URL = re.compile(r"url\s*=\s*['\"]?([^'\";]+)", re.IGNORECASE)


def readable_text(url: str, body: str, content_type: str) -> str:
    """`page_text` for an HTML page; any other body as it came.

    A raw README, a JSON document or a reStructuredText file run through the HTML cleanup lost its
    line breaks and its code blocks. Without a content type the body itself decides.
    """
    if urlsplit(url).netloc.lower() in _NOT_HTML_HOSTS:
        return body
    media_type = content_type.split(";")[0].strip().lower()
    is_html = "html" in media_type if media_type else bool(_HTML_START.match(body))
    return page_text(body) if is_html else body


def meta_refresh_target(html: str, base_url: str) -> str | None:
    """The page a `<meta http-equiv="refresh">` sends the reader to, or None.

    Documentation roots such as a project's `/` often redirect this way to `en/stable/`, and the
    redirecting page has no text.
    """
    soup = BeautifulSoup(html, "html.parser")
    tag = soup.find("meta", attrs={"http-equiv": re.compile("^refresh$", re.IGNORECASE)})
    if tag is None:
        return None
    match = _REFRESH_URL.search(str(tag.get("content") or ""))
    return urljoin(base_url, match.group(1).strip()) if match else None
