"""Builds the browse facet cube from Postgres: one GROUP BY over the facet columns.

`load_facet_cube` is shared by the two callers: the catalogue-wide source below
(no conditions, cached by `CachedFacetCube`) and the read repository, which
builds a cube on the fly when a browse is narrowed by something the cube has
no dimension for (author, year, library, availability).

The cached cubes are built in the background on the API's sessions, which carry
a short `statement_timeout` for requests; their loads lift it for their own
transaction (`_long_read`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, text

from bibliohack.catalog.domain.facet_cube import FACET_DIMENSIONS, FacetCell, FacetCube
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.catalog.infrastructure.postgres.scope_sql import (
    conditions_for,
    unavailable_records,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from sqlalchemy.sql.elements import ColumnElement

    from bibliohack.catalog.domain.facet_cube import CubeScope


async def load_facet_cube(
    session: AsyncSession, conditions: Sequence[ColumnElement[bool]] = ()
) -> FacetCube:
    """Count records per combination of facet values, over the rows `conditions` keep."""
    columns = [getattr(BibliographicRecordModel, d) for d in FACET_DIMENSIONS]
    stmt = select(*columns, func.count()).where(*conditions).group_by(*columns)
    rows = (await session.execute(stmt)).all()
    return FacetCube(
        FacetCell(genre=g, language=lang, audience=a, literary_form=f, records=int(n))
        for g, lang, a, f, n in rows
    )


class PostgresFacetCubeSource:
    """`FacetCubeSource` for the whole catalogue, on a session of its own.

    It opens its own session because the cache refreshes it in the background,
    after the request that triggered the refresh has returned its session.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def load(self) -> FacetCube:
        async with self._session_factory() as session, session.begin():
            await _long_read(session)
            return await load_facet_cube(session)


# A cached cube is built behind the reader, never inside a request, so it may
# take longer than the API's per-statement cap; `work_mem` keeps its hashes and
# sorts off disk.
_LONG_READ_TIMEOUT = "120s"
_LONG_READ_WORK_MEM = "64MB"


async def _long_read(session: AsyncSession) -> None:
    """Make the session's open transaction a consistent, long-running read."""
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
    await session.execute(text(f"SET LOCAL statement_timeout = '{_LONG_READ_TIMEOUT}'"))
    await session.execute(text(f"SET LOCAL work_mem = '{_LONG_READ_WORK_MEM}'"))


async def load_scoped_facet_cube(session: AsyncSession, scope: CubeScope) -> FacetCube:
    """The cube of the records in `scope`: held in the reader's libraries and/or
    with a copy on the shelf now.

    «Disponible» across the whole catalogue is the catalogue minus the ~35k
    records with no copy on the shelf: two small aggregates instead of testing
    every one of 10.8M copies (~40 s on prod). Both must read the same
    snapshot — call it inside a REPEATABLE READ transaction, as `_long_read`
    sets up. Any other scope is a few hundred thousand copies at most and is
    counted directly.
    """
    if scope.library_branch_codes is None and scope.available_only and scope.available_at is None:
        everything = await load_facet_cube(session)
        unavailable = await load_facet_cube(
            session, [BibliographicRecordModel.id.in_(unavailable_records())]
        )
        return everything.minus(unavailable)
    return await load_facet_cube(session, conditions_for(scope))


class PostgresScopedFacetCubeSource:
    """`FacetCubeSource` for one `CubeScope`, on a session of its own."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], scope: CubeScope) -> None:
        self._session_factory = session_factory
        self._scope = scope

    async def load(self) -> FacetCube:
        async with self._session_factory() as session, session.begin():
            await _long_read(session)
            return await load_scoped_facet_cube(session, self._scope)


class PostgresScopedFacetCubes:
    """`ScopedFacetCubes` straight from Postgres, uncached (tests)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def load(self, scope: CubeScope) -> FacetCube:
        return await PostgresScopedFacetCubeSource(self._session_factory, scope).load()
