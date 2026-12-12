"""Postgres adapter for `RelationPrewarmer`: `pg_prewarm(rel, 'read')`.

'read' fills the OS page cache, not shared_buffers: the hot index (4.8 GB) is
larger than shared_buffers (2 GB), so loading it there would only evict itself.
Needs the pg_prewarm extension (migration 0027).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_RELATION = text("SELECT to_regclass(:relation)")
_PREWARM = text("SELECT pg_prewarm(to_regclass(:relation), 'read')")


class PostgresPrewarmer:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def prewarm(self, relation: str) -> int:
        if (await self._session.execute(_RELATION, {"relation": relation})).scalar() is None:
            msg = f'relation "{relation}" does not exist'
            raise LookupError(msg)
        blocks = (await self._session.execute(_PREWARM, {"relation": relation})).scalar()
        return int(blocks or 0)
