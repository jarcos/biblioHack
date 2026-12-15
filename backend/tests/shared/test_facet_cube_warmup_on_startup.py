"""The API warms its facet cubes at startup, behind the reader, when told to.

Off by default (tests and dev would scan their databases at every app start);
prod turns it on in docker-compose.prod.yml.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI

from bibliohack.catalog.application.use_cases.warm_facet_cubes import WarmFacetCubes
from bibliohack.interfaces.http import app as app_module
from bibliohack.interfaces.http.dependencies import (
    _catalogue_facets_for_url,
    _scoped_facets_for_url,
    build_facet_cube_warmer,
)
from bibliohack.shared.infrastructure.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator


class _Warmer:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.finished = False

    async def execute(self) -> None:
        self.started.set()
        await self.release.wait()
        self.finished = True


@pytest.fixture
def warmer(monkeypatch: pytest.MonkeyPatch) -> _Warmer:
    fake = _Warmer()
    monkeypatch.setattr(app_module, "build_facet_cube_warmer", lambda _settings: fake)
    return fake


def _settings(monkeypatch: pytest.MonkeyPatch, *, warm: bool) -> None:
    monkeypatch.setattr(
        app_module, "get_settings", lambda: Settings(warm_facet_cubes_on_startup=warm)
    )


async def test_startup_does_not_wait_for_the_cubes(
    monkeypatch: pytest.MonkeyPatch, warmer: _Warmer
) -> None:
    _settings(monkeypatch, warm=True)
    async with app_module.lifespan(FastAPI()):
        await asyncio.wait_for(warmer.started.wait(), timeout=1)
        assert not warmer.finished  # the app is serving while the cubes build
        warmer.release.set()
        await asyncio.sleep(0)


async def test_shutdown_stops_a_warmup_still_running(
    monkeypatch: pytest.MonkeyPatch, warmer: _Warmer
) -> None:
    _settings(monkeypatch, warm=True)
    async with app_module.lifespan(FastAPI()):
        await asyncio.wait_for(warmer.started.wait(), timeout=1)
    assert not warmer.finished


async def test_nothing_is_warmed_unless_asked(
    monkeypatch: pytest.MonkeyPatch, warmer: _Warmer
) -> None:
    _settings(monkeypatch, warm=False)
    async with app_module.lifespan(FastAPI()):
        await asyncio.sleep(0.01)
    assert not warmer.started.is_set()


@pytest.fixture
def _fresh_caches() -> Iterator[None]:
    _catalogue_facets_for_url.cache_clear()
    _scoped_facets_for_url.cache_clear()
    yield
    _catalogue_facets_for_url.cache_clear()
    _scoped_facets_for_url.cache_clear()


@pytest.mark.usefixtures("_fresh_caches")
def test_the_warmer_fills_the_caches_requests_read() -> None:
    settings = Settings(database_url="postgresql+asyncpg://u:p@db.invalid:5432/bibliohack")
    warmer = build_facet_cube_warmer(settings)
    assert isinstance(warmer, WarmFacetCubes)
    assert warmer._catalogue is _catalogue_facets_for_url(settings.database_url)
    assert warmer._scoped is _scoped_facets_for_url(settings.database_url)
