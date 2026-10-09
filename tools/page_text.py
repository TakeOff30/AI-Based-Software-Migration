"""Readable text of a fetched web page, for agents that read documentation."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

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
