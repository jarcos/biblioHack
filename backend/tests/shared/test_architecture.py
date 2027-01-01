"""The dependency rule of docs/architecture/overview.md, checked on every import.

`domain` <- `application` <- `infrastructure` and `interfaces`. The debt that
already existed is listed by name: the list may only get shorter.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "bibliohack"
FRAMEWORKS = {"fastapi", "sqlalchemy", "httpx", "redis", "dramatiq", "typer", "pgvector"}
OUTER_LAYERS = {"infrastructure", "interfaces"}

KNOWN_DEBT = {
    ("catalog/application/use_cases/scrape_one_task.py", "sqlalchemy"),
    (
        "catalog/application/use_cases/scrape_one_task.py",
        "bibliohack.catalog.infrastructure.absysnet.parser",
    ),
    (
        "catalog/application/use_cases/recompute_relevance.py",
        "bibliohack.catalog.infrastructure.postgres.relevance_repository",
    ),
    (
        "reading_history/application/use_cases/import_shelf.py",
        "bibliohack.reading_history.infrastructure.goodreads.csv_parser",
    ),
}


def _imports(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
    return found


def _forbidden(layer: str, module: str) -> str | None:
    """`module` as the violation it is for `layer`, or None when it is allowed."""
    root, *rest = module.split(".")
    if root in FRAMEWORKS:
        return root
    if root != "bibliohack":
        return None
    outer = OUTER_LAYERS | ({"application"} if layer == "domain" else set())
    return module if outer & set(rest) else None


def _violations() -> set[tuple[str, str]]:
    return {
        (path.relative_to(SRC).as_posix(), violation)
        for layer in ("domain", "application")
        for path in SRC.glob(f"*/{layer}/**/*.py")
        for module in _imports(path.read_text(encoding="utf-8"))
        if (violation := _forbidden(layer, module)) is not None
    }


def test_dependencies_point_inward() -> None:
    assert _violations() - KNOWN_DEBT == set()


def test_paid_debt_leaves_the_list() -> None:
    assert KNOWN_DEBT - _violations() == set()


def test_the_rule_sees_a_leak() -> None:
    assert _imports("from sqlalchemy.orm import Session") == {"sqlalchemy.orm"}
    assert _forbidden("domain", "sqlalchemy.orm") == "sqlalchemy"
    assert _forbidden("domain", "bibliohack.catalog.application.ports") is not None
    assert _forbidden("application", "bibliohack.catalog.application.ports") is None
    assert _forbidden("application", "bibliohack.covers.infrastructure.postgres.models")
