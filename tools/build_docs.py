#!/usr/bin/env python3
"""Generate the human-readable docs/site/ HTML from canonical Markdown.

Single source of truth: the Markdown files listed in ``PAGES``. The styled HTML
under ``docs/site/`` is a build artifact — never edit it by hand. Run via
``make docs``; CI regenerates and fails on any diff (see .github/workflows).
It also fails on a broken link, in those pages or in the repository's other
Markdown files.

Deps: markdown, jinja2, pyyaml (tools/requirements.txt).
"""

from __future__ import annotations

import pathlib
import shutil
import sys

import doc_links
import markdown
import yaml
from jinja2 import Template

ROOT = pathlib.Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
SITE = DOCS / "site"
INDEX = DOCS / "README.md"
TEMPLATE = Template((ROOT / "tools" / "doc_template.html").read_text(encoding="utf-8"))

# (source_md, output_html, nav_label) — order defines the nav crumbs.
PAGES: list[tuple[pathlib.Path, str, str]] = [
    (INDEX, "index.html", "Start"),
    (DOCS / "architecture" / "overview.md", "overview.html", "System overview"),
    (DOCS / "architecture" / "data-model.md", "data-model.html", "Data model"),
    (DOCS / "architecture" / "catalogue-ingest.md", "catalogue-ingest.html", "Catalogue ingest"),
    (
        DOCS / "architecture" / "search-and-recommendations.md",
        "search-and-recommendations.html",
        "Search and recommendations",
    ),
    (
        DOCS / "architecture" / "accounts-and-shelves.md",
        "accounts-and-shelves.html",
        "Accounts and shelves",
    ),
    (DOCS / "architecture" / "decisions.md", "decisions.html", "Decisions"),
    (DOCS / "operations" / "development.md", "development.html", "Development"),
    (DOCS / "operations" / "deployment.md", "deployment.html", "Deployment"),
    (DOCS / "operations" / "production.md", "production.html", "Production runbook"),
    (DOCS / "operations" / "hibernation.md", "hibernation.html", "Hibernation"),
    (DOCS / "operations" / "incidents.md", "incidents.html", "Incidents"),
    (DOCS / "project" / "status.md", "status.html", "Status"),
    (DOCS / "project" / "history.md", "history.html", "History"),
    (DOCS / "project" / "marc-dump-request.md", "marc-dump-request.html", "MARC dump request"),
]

# Not part of the site, but their links are checked too.
ALSO_CHECKED = [
    *sorted(ROOT.glob("*.md")),
    *(ROOT / folder / INDEX.name for folder in ("backend", "frontend")),
]

MD_EXTENSIONS = ["tables", "fenced_code", "attr_list", "sane_lists", "toc"]


def parse_front_matter(text: str) -> tuple[dict, str]:
    """Split optional leading ``---`` YAML front matter from the body."""
    if text.startswith("---\n"):
        _, fm, body = text.split("---\n", 2)
        return (yaml.safe_load(fm) or {}), body
    return {}, text


def problems() -> list[str]:
    """Missing sources, pages left out of the site, and broken links."""
    listed = [src for src, *_ in PAGES]
    missing = [src for src in listed if not src.exists()]
    if missing:
        return [f"missing source: {src.relative_to(ROOT)}" for src in missing]
    unlisted = [src for src in sorted(DOCS.rglob("*.md")) if src not in listed]
    return [f"not in PAGES: {src.relative_to(ROOT)}" for src in unlisted] + [
        f"broken link in {src.relative_to(ROOT)}: {link}"
        for src in [*listed, *ALSO_CHECKED]
        for link in doc_links.broken(src)
    ]


def build() -> int:
    found = problems()
    if found:
        print("ERROR:\n  " + "\n  ".join(found), file=sys.stderr)
        return 1

    SITE.mkdir(parents=True, exist_ok=True)
    nav = [(label, out) for (_src, out, label) in PAGES]
    outputs = {src: out for (src, out, _label) in PAGES}
    for src, out, label in PAGES:
        meta, body = parse_front_matter(src.read_text(encoding="utf-8"))
        html = markdown.markdown(body, extensions=MD_EXTENSIONS, output_format="html5")
        page = TEMPLATE.render(
            title=meta.get("title", f"biblioHack — {label}"),
            h1=meta.get("h1", "📚 biblioHack"),
            tagline=meta.get("tagline", ""),
            body=doc_links.to_site(html, src, outputs),
            nav=nav,
            current=out,
        )
        (SITE / out).write_text(page, encoding="utf-8")
        print(f"  {src.relative_to(ROOT)} -> {(SITE / out).relative_to(ROOT)}")

    for stale in sorted(SITE.glob("*.html")):
        if stale.name not in outputs.values():
            stale.unlink()
            print(f"  removed {stale.relative_to(ROOT)}")
    shutil.copyfile(DOCS / "favicon.svg", SITE / "favicon.svg")
    shutil.copyfile(ROOT / "tools" / "doc_style.css", SITE / "style.css")
    print(f"Built {len(PAGES)} pages into {SITE.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
