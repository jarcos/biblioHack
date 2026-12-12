"""The whole-catalogue facet cube, cached in process.

Loading the cube is one full scan of the catalogue (seconds on the NAS), and
the unfiltered /browse — the catalogue's front door — needs it on every view.
The cache serves the cube it has and, once it is older than its TTL, refreshes
it in the background: one reader per process ever waits for a load, the very
first one.
"""

from __future__ import annotations

import asyncio

import pytest

from bibliohack.catalog.domain.facet_cube import CubeScope, FacetCell, FacetCube, FacetSelection
from bibliohack.catalog.infrastructure.facet_cube_cache import (
    CachedFacetCube,
    CachedScopedFacetCubes,
)


def _cube(records: int) -> FacetCube:
    return FacetCube([FacetCell("poetry", "spa", "adult", "fiction", records)])


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Source:
    """Counts loads; each load returns a cube of `loads` records."""

    def __init__(self) -> None:
        self.loads = 0
        self.fail = False
        self.gate: asyncio.Event | None = None

    async def load(self) -> FacetCube:
        self.loads += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            msg = "database went away"
            raise RuntimeError(msg)
        return _cube(self.loads)


def _total(cube: FacetCube) -> int:
    return cube.total(FacetSelection())


async def _settle() -> None:
    """Let a background refresh task run to completion."""
    for _ in range(5):
        await asyncio.sleep(0)


async def test_first_load_waits_for_the_source_and_later_reads_are_cached() -> None:
    source, clock = _Source(), _Clock()
    cache = CachedFacetCube(source, ttl_seconds=600, clock=clock)

    assert _total(await cache.load()) == 1
    clock.now += 599
    assert _total(await cache.load()) == 1
    assert source.loads == 1


async def test_concurrent_first_reads_share_one_load() -> None:
    source = _Source()
    source.gate = asyncio.Event()
    cache = CachedFacetCube(source, ttl_seconds=600, clock=_Clock())

    readers = [asyncio.create_task(cache.load()) for _ in range(3)]
    await _settle()
    source.gate.set()
    cubes = await asyncio.gather(*readers)

    assert source.loads == 1
    assert {_total(c) for c in cubes} == {1}


async def test_a_stale_cube_is_served_while_it_refreshes_in_the_background() -> None:
    source, clock = _Source(), _Clock()
    cache = CachedFacetCube(source, ttl_seconds=600, clock=clock)
    await cache.load()

    clock.now += 601
    assert _total(await cache.load()) == 1  # stale, served at once
    await _settle()
    assert source.loads == 2
    assert _total(await cache.load()) == 2  # the refreshed one


async def test_only_one_refresh_runs_at_a_time() -> None:
    source, clock = _Source(), _Clock()
    cache = CachedFacetCube(source, ttl_seconds=600, clock=clock)
    await cache.load()

    source.gate = asyncio.Event()
    clock.now += 601
    for _ in range(3):
        await cache.load()
    await _settle()
    source.gate.set()
    await _settle()

    assert source.loads == 2


async def test_a_failed_refresh_keeps_serving_the_stale_cube_and_retries() -> None:
    source, clock = _Source(), _Clock()
    cache = CachedFacetCube(source, ttl_seconds=600, clock=clock)
    await cache.load()

    source.fail = True
    clock.now += 601
    assert _total(await cache.load()) == 1
    await _settle()
    assert _total(await cache.load()) == 1  # still the old one
    await _settle()

    source.fail = False
    await cache.load()
    await _settle()
    assert _total(await cache.load()) == 4  # loads: 1 ok, 2 and 3 failed, 4 ok


async def test_a_failed_first_load_raises_and_the_next_read_retries() -> None:
    source = _Source()
    source.fail = True
    cache = CachedFacetCube(source, ttl_seconds=600, clock=_Clock())

    with pytest.raises(RuntimeError, match="went away"):
        await cache.load()

    source.fail = False
    assert _total(await cache.load()) == 2


def test_ttl_must_be_positive() -> None:
    with pytest.raises(ValueError, match="ttl"):
        CachedFacetCube(_Source(), ttl_seconds=0)


# Scoped cubes (the reader's libraries, «solo disponibles») are cached one per
# CubeScope. Scopes are bounded; the least recently read one goes first.


_ANYWHERE = CubeScope(available_only=True)


def _at(branch: str) -> CubeScope:
    return CubeScope(available_only=True, available_at=branch)


class _KeyedSources:
    def __init__(self) -> None:
        self.built: list[CubeScope] = []
        self.sources: dict[CubeScope, _Source] = {}

    def __call__(self, key: CubeScope) -> _Source:
        self.built.append(key)
        source = _Source()
        self.sources[key] = source
        return source


async def test_each_key_gets_its_own_cached_cube() -> None:
    sources = _KeyedSources()
    cubes = CachedScopedFacetCubes(sources, ttl_seconds=60, max_keys=4)
    await cubes.load(_ANYWHERE)
    await cubes.load(_at("HU01"))
    await cubes.load(_ANYWHERE)
    await cubes.load(_at("HU01"))
    assert sources.built == [_ANYWHERE, _at("HU01")]
    assert sources.sources[_ANYWHERE].loads == 1
    assert sources.sources[_at("HU01")].loads == 1


async def test_the_least_recently_read_key_is_dropped_past_the_bound() -> None:
    sources = _KeyedSources()
    cubes = CachedScopedFacetCubes(sources, ttl_seconds=60, max_keys=2)
    await cubes.load(_at("A"))
    await cubes.load(_at("B"))
    await cubes.load(_at("A"))  # B is now the least recently read
    await cubes.load(_at("C"))  # evicts B
    await cubes.load(_at("A"))
    await cubes.load(_at("B"))  # rebuilt
    assert sources.built == [_at("A"), _at("B"), _at("C"), _at("B")]


async def test_keyed_cubes_refresh_behind_the_reader_like_the_catalogue_cube() -> None:
    sources = _KeyedSources()
    clock = _Clock()
    cubes = CachedScopedFacetCubes(sources, ttl_seconds=60, max_keys=2, clock=clock)
    assert _total(await cubes.load(_ANYWHERE)) == 1
    clock.now += 61
    assert _total(await cubes.load(_ANYWHERE)) == 1  # stale one served
    await _settle()
    assert _total(await cubes.load(_ANYWHERE)) == 2


def test_keyed_cubes_need_room_for_at_least_one_key() -> None:
    with pytest.raises(ValueError, match="max_keys"):
        CachedScopedFacetCubes(_KeyedSources(), ttl_seconds=60, max_keys=0)
