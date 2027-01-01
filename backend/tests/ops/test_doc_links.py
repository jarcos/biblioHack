"""The docs generator's links: `.md` in the source, `.html` in the site, none broken.

The Markdown is read on GitHub as well, so its links must be the real paths.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[3]


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("doc_links", REPO / "tools/doc_links.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


doc_links = _load()


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    (tmp_path / "ops").mkdir()
    (tmp_path / "README.md").write_text("# Start\n", encoding="utf-8")
    (tmp_path / "ops/run.md").write_text(
        "# Run\n\n## When it's down: 3 steps\n\n```sh\n# not a heading\n```\n", encoding="utf-8"
    )
    return tmp_path


def test_rewrites_links_between_pages_and_keeps_the_anchor(docs: Path) -> None:
    pages = {docs / "README.md": "index.html", docs / "ops/run.md": "run.html"}
    html = '<a href="ops/run.md#when">a</a> <a href="https://x.org/a.md">b</a>'
    assert doc_links.to_site(html, docs / "README.md", pages) == (
        '<a href="run.html#when">a</a> <a href="https://x.org/a.md">b</a>'
    )
    assert doc_links.to_site('<a href="../README.md">', docs / "ops/run.md", pages) == (
        '<a href="index.html">'
    )


@pytest.mark.parametrize(
    "link",
    ["ops/run.md", "ops/run.md#when-its-down-3-steps", "#start", "https://x.org/no.md", "ops"],
)
def test_accepts_links_that_lead_somewhere(docs: Path, link: str) -> None:
    (docs / "README.md").write_text(f"# Start\n\n[x]({link})\n", encoding="utf-8")
    assert doc_links.broken(docs / "README.md") == []


@pytest.mark.parametrize("link", ["ops/gone.md", "ops/run.md#gone", "ops/run.md#not-a-heading"])
def test_reports_links_that_lead_nowhere(docs: Path, link: str) -> None:
    (docs / "README.md").write_text(f"# Start\n\n[x]({link})\n", encoding="utf-8")
    assert doc_links.broken(docs / "README.md") == [link]


def test_ignores_links_inside_code(docs: Path) -> None:
    (docs / "README.md").write_text("```\n[x](gone.md)\n```\n`[y](gone.md)`\n", encoding="utf-8")
    assert doc_links.broken(docs / "README.md") == []
