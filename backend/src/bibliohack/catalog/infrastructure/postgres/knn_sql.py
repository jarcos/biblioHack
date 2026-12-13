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
from sqlalchemy import cast, literal

from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.sql.elements import ColumnElement

_DIMENSIONS = 1024


def cosine_distance_to(vector: Sequence[float]) -> ColumnElement[Any]:
    """`embedding::halfvec(1024) <=> vector::halfvec(1024)`."""
    half = HALFVEC(_DIMENSIONS)
    embedding = cast(BibliographicRecordModel.embedding, half)
    distance = embedding.cosine_distance(cast(literal(list(vector), half), half))
    return typed("ColumnElement[Any]", distance)
