"""In-process cache for the whole-catalogue facet cube (stale-while-revalidate).

Building the cube is one full scan of the catalogue, seconds on the NAS. The
counts are a view of a mirror that grows by a few thousand records a day, so a
cube some minutes old is as good as a fresh one. This cache keeps the last cube
and, once it is older than its TTL, hands it out unchanged while one background
task builds the next. Only the first reader after a process start waits for a
load; concurrent first readers share it.

A failed refresh is logged and the stale cube keeps being served; the next read
tries again. A failed *first* load has nothing to fall back on and raises.

The cache is per process (per uvicorn worker), which is fine: each worker pays
one load at start, and their cubes differ by at most one TTL of crawling.
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    from collections.abc import Callable

    from bibliohack.catalog.application.ports import FacetCubeSource
    from bibliohack.catalog.domain.facet_cube import CubeScope, FacetCube


class CachedFacetCube:
    """A `FacetCubeSource` that serves a cached cube and refreshes it behind the reader."""

    def __init__(
        self,
        source: FacetCubeSource,
        *,
        ttl_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds <= 0:
            msg = f"ttl_seconds must be positive, got {ttl_seconds}"
            raise ValueError(msg)
        self._source = source
        self._ttl = ttl_seconds
        self._clock = clock
        self._cube: FacetCube | None = None
        self._loaded_at = 0.0
        self._first_load = asyncio.Lock()
        # Held so the running refresh isn't garbage-collected mid-flight.
        self._refresh: asyncio.Task[None] | None = None

    async def load(self) -> FacetCube:
        cube = self._cube
        if cube is None:
            return await self._load_first()
        if self._is_stale() and self._refresh is None:
            self._refresh = asyncio.create_task(self._refresh_behind_the_reader())
        return cube

    def _is_stale(self) -> bool:
        return self._clock() - self._loaded_at >= self._ttl

    async def _load_first(self) -> FacetCube:
        async with self._first_load:
            if self._cube is None:
                self._keep(await self._source.load())
            assert self._cube is not None
            return self._cube

    async def _refresh_behind_the_reader(self) -> None:
        try:
            self._keep(await self._source.load())
        except Exception as exc:  # keep serving the stale cube; the next read retries
            structlog.get_logger().warning(
                "facet_cube.refresh_failed",
                error_type=type(exc).__name__,
                error=str(exc),
            )
        finally:
            self._refresh = None

    def _keep(self, cube: FacetCube) -> None:
        self._cube = cube
        self._loaded_at = self._clock()


class CachedScopedFacetCubes:
    """`ScopedFacetCubes` as one `CachedFacetCube` per `CubeScope`, built on first read.

    Readers concentrate on a few libraries, so at most `max_keys` cubes are
    kept; the least recently read one is dropped first and rebuilt if it is
    asked for again.
    """

    def __init__(
        self,
        source_for: Callable[[CubeScope], FacetCubeSource],
        *,
        ttl_seconds: float,
        max_keys: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_keys < 1:
            msg = f"max_keys must be at least 1, got {max_keys}"
            raise ValueError(msg)
        self._source_for = source_for
        self._ttl = ttl_seconds
        self._max_keys = max_keys
        self._clock = clock
        self._cubes: OrderedDict[CubeScope, CachedFacetCube] = OrderedDict()

    async def load(self, scope: CubeScope) -> FacetCube:
        cached = self._cubes.get(scope)
        if cached is None:
            cached = CachedFacetCube(
                self._source_for(scope), ttl_seconds=self._ttl, clock=self._clock
            )
            self._cubes[scope] = cached
            while len(self._cubes) > self._max_keys:
                self._cubes.popitem(last=False)
        else:
            self._cubes.move_to_end(scope)
        return await cached.load()
