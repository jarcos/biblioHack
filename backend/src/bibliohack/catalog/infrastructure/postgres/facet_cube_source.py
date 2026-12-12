"""Builds the browse facet cube from Postgres: one GROUP BY over the facet columns.

`load_facet_cube` is shared by the two callers: the catalogue-wide source below
(no conditions, cached by `CachedFacetCube`) and the read repository, which
builds a cube on the fly when a browse is narrowed by something the cube has
no dimension for (author, year, library, availability).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select

from bibliohack.catalog.domain.facet_cube import FACET_DIMENSIONS, FacetCell, FacetCube
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    from sqlalchemy.sql.elements import ColumnElement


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
        async with self._session_factory() as session:
            return await load_facet_cube(session)
