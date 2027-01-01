"""Postgres notices that its client is gone and drops the query.

`run-job.sh` kills a job that overruns, but Postgres only looks at the socket
when it has rows to send: ~100 killed `covers` queries ran for days and blocked
a migration (2026-12-12). Crawler sessions have no `statement_timeout`, so the
check has to be on the connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from testcontainers.postgres import PostgresContainer

from bibliohack.shared.infrastructure.db import make_engine
from bibliohack.shared.infrastructure.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_RUNNING = text(
    "SELECT count(*) FROM pg_stat_activity "
    "WHERE state = 'active' AND query LIKE '%pg_sleep(60)%' AND pid <> pg_backend_pid()"
)


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        yield container.get_connection_url().replace("postgresql+psycopg2", "postgresql+asyncpg")
    finally:
        container.stop()


async def test_the_query_of_a_killed_client_stops(database_url: str) -> None:
    settings = Settings(database_url=database_url, database_client_check_seconds=0.5)
    victim, observer = make_engine(settings), make_engine(settings)
    try:
        async with observer.connect() as watching:
            watching = await watching.execution_options(isolation_level="AUTOCOMMIT")
            connection = await victim.connect()
            driver = (await connection.get_raw_connection()).driver_connection
            assert driver is not None
            query = asyncio.create_task(driver.execute("SELECT pg_sleep(60)"))
            await _until(lambda: _count(watching), expected=1)

            # What the kernel does to the socket of a killed process.
            driver._transport.abort()
            await _until(lambda: _count(watching), expected=0)

            with contextlib.suppress(Exception):
                await query
            with contextlib.suppress(Exception):
                await connection.invalidate()
    finally:
        await victim.dispose()
        await observer.dispose()


async def _count(connection) -> int:  # type: ignore[no-untyped-def]
    return int((await connection.execute(_RUNNING)).scalar_one())


async def _until(read, *, expected: int, within: float = 10.0) -> None:  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + within
    while (seen := await read()) != expected:
        assert time.monotonic() < deadline, f"still {seen} running, expected {expected}"
        await asyncio.sleep(0.1)
