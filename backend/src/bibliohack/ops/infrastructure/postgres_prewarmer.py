"""Postgres adapter for `RelationPrewarmer`: `pg_prewarm(rel, 'buffer')`.

'buffer' loads the relation into shared_buffers, not just the OS page cache.
On 2026-12-13 an SMB copy on the NAS pushed the OS cache out within minutes of
a deploy, so 'read' left new semantic searches reading ~4,000 blocks from the
HDDs (5-12 s). The hot set (half-precision index 1.6 GB plus the latest copy
status 1 GB) fits in shared_buffers (4 GB). Needs pg_prewarm (migration 0027).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

_RELATION = text("SELECT to_regclass(:relation)")
_PREWARM = text("SELECT pg_prewarm(to_regclass(:relation), 'buffer')")
# The TOAST table and its index are named after the table's OID, so the name
# differs in each database.
_TOAST_INDEX = text(
    "SELECT i.indexrelid::regclass::text FROM pg_class t "
    "JOIN pg_index i ON i.indrelid = t.reltoastrelid "
    "WHERE t.oid = to_regclass(:table)"
)


class PostgresPrewarmer:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def prewarm(self, relation: str) -> int:
        if (await self._session.execute(_RELATION, {"relation": relation})).scalar() is None:
            msg = f'relation "{relation}" does not exist'
            raise LookupError(msg)
        blocks = (await self._session.execute(_PREWARM, {"relation": relation})).scalar()
        return int(blocks or 0)

    async def toast_index_of(self, table: str) -> str:
        name = (await self._session.execute(_TOAST_INDEX, {"table": table})).scalar()
        if name is None:
            msg = f'table "{table}" has no TOAST index'
            raise LookupError(msg)
        return str(name)
