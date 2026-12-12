"""The catalogue facet cube is shared by every request of a process.

Each request gets the same cached source, so they share one cube and one
background refresh, instead of every request building its own (a full scan).
Building it touches no database: the engine connects lazily.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bibliohack.catalog.infrastructure.facet_cube_cache import (
    CachedFacetCube,
    CachedScopedFacetCubes,
)
from bibliohack.interfaces.http.dependencies import (
    _catalogue_facets_for_url,
    _scoped_facets_for_url,
    get_catalogue_facets,
    get_scoped_facets,
)
from bibliohack.shared.infrastructure.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def settings() -> Iterator[Settings]:
    _catalogue_facets_for_url.cache_clear()
    yield Settings(database_url="postgresql+asyncpg://u:p@db.invalid:5432/bibliohack")
    _catalogue_facets_for_url.cache_clear()


def test_every_request_shares_one_cached_catalogue_cube(settings: Settings) -> None:
    first = get_catalogue_facets(settings)
    assert isinstance(first, CachedFacetCube)
    assert get_catalogue_facets(settings) is first


def test_every_request_shares_one_set_of_scoped_cubes(settings: Settings) -> None:
    _scoped_facets_for_url.cache_clear()
    try:
        first = get_scoped_facets(settings)
        assert isinstance(first, CachedScopedFacetCubes)
        assert get_scoped_facets(settings) is first
    finally:
        _scoped_facets_for_url.cache_clear()
