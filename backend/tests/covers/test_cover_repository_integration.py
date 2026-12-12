"""PostgresCoverRepository against a real database.

Regression 2026-12-12: the 2-hourly `covers` job's "ISBNs with no cover yet"
query was `isbn NOT IN (SELECT isbn_13 FROM covers)`. While the covers list
fits in work_mem, Postgres hashes it. Once the table outgrew that, every
catalogue ISBN was compared against the whole list. The query never finished:
run-job.sh killed the client at its timeout, the server kept going, and a new
one started every two hours. About 100 were still running after 8 days, holding
back migration 0025's concurrent index builds.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

from bibliohack.catalog.infrastructure.absysnet.parser import ParsedRecord
from bibliohack.catalog.infrastructure.postgres.catalog_ingest_repository import (
    PostgresCatalogIngestRepository,
)
from bibliohack.covers.domain.cover import Cover, CoverStatus
from bibliohack.covers.infrastructure.postgres.cover_repository import PostgresCoverRepository

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

pytestmark = pytest.mark.integration

_COVERED = "9788433920416"
_UNCOVERED = ("9788420471839", "9788497592208")


@pytest_asyncio.fixture(scope="module")
async def database() -> AsyncIterator[str]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        sync_url = container.get_connection_url().replace(
            "postgresql+psycopg2", "postgresql+psycopg"
        )
        async_url = sync_url.replace("postgresql+psycopg", "postgresql+asyncpg")
        os.environ["DATABASE_URL_SYNC"] = sync_url
        os.environ["DATABASE_URL"] = async_url
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        backend = Path(__file__).resolve().parents[2]
        cfg = Config(str(backend / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend / "alembic"))
        command.upgrade(cfg, "head")

        engine = create_async_engine(async_url)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session, session.begin():
            ingest = PostgresCatalogIngestRepository(session)
            for titn, isbn in enumerate((_COVERED, *_UNCOVERED), start=1):
                await ingest.persist_parsed_record(
                    parsed=ParsedRecord(titn=titn, title=f"Libro {titn}", isbns=(isbn,)),
                    copies=[],
                    source_url=f"https://example.test/?TITN={titn}",
                    source_hash=bytes([titn]) * 32,
                )
            await PostgresCoverRepository(session).upsert(
                Cover(isbn_13=_COVERED, status=CoverStatus.RESOLVED)
            )
        await engine.dispose()
        yield async_url
    finally:
        container.stop()


async def test_lists_the_isbns_that_have_no_cover_row_yet(database: str) -> None:
    engine = create_async_engine(database)
    try:
        async with async_sessionmaker(engine)() as session:
            isbns = await PostgresCoverRepository(session).isbns_needing_cover(limit=10)
    finally:
        await engine.dispose()

    assert sorted(isbns) == sorted(_UNCOVERED)


async def test_the_pending_isbn_query_is_an_anti_join_whatever_work_mem_is(
    database: str,
) -> None:
    """The plan must not depend on the covers list fitting in memory. With the
    smallest work_mem Postgres allows, NOT IN can only re-scan the list for
    every ISBN. An anti-join scales with the two tables."""
    captured: list[tuple[str, object]] = []

    def _grab(
        _conn: object,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if "FROM isbns" in statement:
            captured.append((statement, parameters))

    engine = create_async_engine(database)
    event.listen(Engine, "before_cursor_execute", _grab)
    try:
        async with async_sessionmaker(engine)() as session:
            await PostgresCoverRepository(session).isbns_needing_cover(limit=10)
        assert len(captured) == 1, captured
        statement, parameters = captured[0]
        async with engine.connect() as conn:
            await conn.exec_driver_sql("SET work_mem = '64kB'")
            rows = await conn.exec_driver_sql("EXPLAIN " + statement, parameters)  # type: ignore[arg-type]
            plan = "\n".join(str(row[0]) for row in rows)
    finally:
        event.remove(Engine, "before_cursor_execute", _grab)
        await engine.dispose()

    assert "Anti Join" in plan, plan
    assert "SubPlan" not in plan, plan
