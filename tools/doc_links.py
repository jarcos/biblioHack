"""Links between the Markdown pages: rewritten for the site, and checked.

Standard library only, so the backend's test suite can import it.
"""

from __future__ import annotations

import os
import pathlib
import re

_CODE = re.compile(r"(?:^```.*?^```)|(?:`[^`\n]*`)", re.MULTILINE | re.DOTALL)
_FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
_LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
_HREF = re.compile(r'href="([^"#]+\.md)(#[^"]*)?"')
_HEADING = re.compile(r"^#{1,6} (.+)$", re.MULTILINE)
_EXTERNAL = re.compile(r"[a-z]+:", re.IGNORECASE)


def _resolve(page: pathlib.Path, target: str) -> pathlib.Path:
    return pathlib.Path(os.path.normpath(page.parent / target))


def to_site(html: str, page: pathlib.Path, pages: dict[pathlib.Path, str]) -> str:
    """Point links to other Markdown pages at the HTML generated from them."""

    def rewrite(match: re.Match[str]) -> str:
        output = pages.get(_resolve(page, match[1]))
        return f'href="{output}{match[2] or ""}"' if output else match[0]

    return _HREF.sub(rewrite, html)


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading (python-markdown's `toc` agrees)."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").lower()
    return re.sub(r"[^\w\- ]", "", text).strip().replace(" ", "-")


def _anchors(page: pathlib.Path) -> set[str]:
    text = _FENCE.sub("", page.read_text(encoding="utf-8"))
    return {_slug(heading) for heading in _HEADING.findall(text)}


def broken(page: pathlib.Path) -> list[str]:
    """The links of a page that lead to no file, or to no heading."""
    found = []
    for link in _LINK.findall(_CODE.sub("", page.read_text(encoding="utf-8"))):
        if _EXTERNAL.match(link):
            continue
        path, _, anchor = link.partition("#")
        target = _resolve(page, path) if path else page
        if not target.exists() or (anchor and anchor not in _anchors(target)):
            found.append(link)
    return found
