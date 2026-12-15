"""WarmFacetCubes — the API builds its facet counts before a reader asks.

Each process builds its cubes on first use: after a deploy the first
«solo disponibles» waited 20-38 s (measured 2026-12-12 and 13). Warming them at
startup moves that wait off the reader. Best-effort: a failure is logged and the
next read builds the cube as before.
"""

from __future__ import annotations

import pytest

from bibliohack.catalog.application.use_cases.warm_facet_cubes import (
    DEFAULT_WARM_SCOPES,
    WarmFacetCubes,
)
from bibliohack.catalog.domain.facet_cube import CubeScope, FacetCube


class _Catalogue:
    def __init__(self, *, fails: bool = False) -> None:
        self.loads = 0
        self.fails = fails

    async def load(self) -> FacetCube:
        self.loads += 1
        if self.fails:
            msg = "database away"
            raise RuntimeError(msg)
        return FacetCube(())


class _Scoped:
    def __init__(self, *, failing: CubeScope | None = None) -> None:
        self.scopes: list[CubeScope] = []
        self.failing = failing

    async def load(self, scope: CubeScope) -> FacetCube:
        self.scopes.append(scope)
        if scope == self.failing:
            msg = "statement timeout"
            raise RuntimeError(msg)
        return FacetCube(())


def test_the_network_wide_available_scope_is_warmed_by_default() -> None:
    expected = (CubeScope.of(available_only=True),)
    assert expected == DEFAULT_WARM_SCOPES


async def test_it_builds_the_catalogue_cube_and_every_scope() -> None:
    catalogue, scoped = _Catalogue(), _Scoped()
    mine = CubeScope.of(library_branch_codes=["SE01"])
    report = await WarmFacetCubes(catalogue, scoped, scopes=(*DEFAULT_WARM_SCOPES, mine)).execute()
    assert catalogue.loads == 1
    assert scoped.scopes == [*DEFAULT_WARM_SCOPES, mine]
    assert report.failed == ()


async def test_a_failure_is_reported_and_the_rest_still_warms() -> None:
    available = DEFAULT_WARM_SCOPES[0]
    mine = CubeScope.of(library_branch_codes=["SE01"])
    catalogue, scoped = _Catalogue(fails=True), _Scoped(failing=available)
    report = await WarmFacetCubes(catalogue, scoped, scopes=(available, mine)).execute()
    assert scoped.scopes == [available, mine]
    assert report.failed == ("catalogue", "scope available_only")


@pytest.mark.parametrize(
    ("scope", "label"),
    [
        (CubeScope.of(available_only=True), "scope available_only"),
        (CubeScope.of(library_branch_codes=["SE02", "SE01"]), "scope libraries=SE01,SE02"),
        (
            CubeScope.of(library_branch_codes=["SE01"], available_only=True, available_at="SE01"),
            "scope libraries=SE01 available_only at=SE01",
        ),
    ],
)
async def test_a_failed_scope_is_named_readably(scope: CubeScope, label: str) -> None:
    report = await WarmFacetCubes(_Catalogue(), _Scoped(failing=scope), scopes=(scope,)).execute()
    assert report.failed == (label,)
