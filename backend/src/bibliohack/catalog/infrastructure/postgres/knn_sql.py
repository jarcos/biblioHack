"""Cosine distance to a record's embedding, in the shape the HNSW index serves.

The index (migration 0028) is on `embedding::halfvec(1024)`, half precision:
the float index had one 1024-float vector per 8 KB page and outgrew the cache
(2026-12-13). Postgres only walks an expression index when the ORDER BY uses
that same expression, so every KNN, here and in other contexts, measures its
distance through `cosine_distance_to`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from typing import cast as typed

from pgvector.sqlalchemy import HALFVEC  # type: ignore[import-untyped]
from sqlalchemy import cast, literal, text

from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

_DIMENSIONS = 1024

# Candidates the HNSW walk weighs (pgvector's default is 40). The walk is in
# memory and only the rows returned read their full vector, so weighing 200 for
# a page of 20 costs milliseconds and keeps the quality of ranking 200: on the
# NAS, 19.5 of the first 20 agree with a walk of 1,000 (2027-01-01).
KNN_EF_SEARCH = 200


def cosine_distance_to(vector: Sequence[float]) -> ColumnElement[Any]:
    """`embedding::halfvec(1024) <=> vector::halfvec(1024)`."""
    half = HALFVEC(_DIMENSIONS)
    embedding = cast(BibliographicRecordModel.embedding, half)
    distance = embedding.cosine_distance(cast(literal(list(vector), half), half))
    return typed("ColumnElement[Any]", distance)


async def prepare_index_walk(session: AsyncSession, *, ef_search: int = KNN_EF_SEARCH) -> None:
    """Set up the HNSW walk for the rest of the transaction.

    Filters apply after the walk has collected `ef_search` candidates; the
    iterative scan keeps walking until the LIMIT is met. `relaxed_order` may
    hand rows back slightly out of order, so the caller sorts them again.
    """
    await session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
    await session.execute(text(f"SET LOCAL hnsw.ef_search = {int(ef_search)}"))
