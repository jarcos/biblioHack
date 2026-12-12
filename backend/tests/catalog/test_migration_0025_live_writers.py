"""Migration 0025 must build its indexes while the crawler keeps writing.

Regression 2026-12-12: the first deploy of 0025 died with `deadlock detected`.
Inside one transaction it ran CREATE INDEX (ShareLock on
`bibliographic_records`) and then DROP INDEX, which needs AccessExclusiveLock.
A crawler transaction that had already read the table was waiting to write
(RowExclusiveLock, blocked by the ShareLock), and the drop was waiting on that
transaction's read lock: each waited on the other, and Postgres aborted the
migration. The embedding backfill writes this table all day, so this is the
normal state of production, not bad luck.

The test sets up exactly that interleaving: a writer holds a read lock, the
migration starts and waits on it, and then the writer writes.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BEFORE = "20260930_0024"
_NEW_INDEXES = ("ix_bibliographic_records_title_titn", "ix_bibliographic_records_newest")


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[Config, str]]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        sync_url = container.get_connection_url().replace(
            "postgresql+psycopg2", "postgresql+psycopg"
        )
        backend_root = Path(__file__).resolve().parents[2]
        cfg = Config(str(backend_root / "alembic.ini"))
        cfg.set_main_option("script_location", str(backend_root / "alembic"))
        # alembic/env.py reads the URL from the settings, not from the Config.
        os.environ["DATABASE_URL_SYNC"] = sync_url
        os.environ["DATABASE_URL"] = sync_url.replace("postgresql+psycopg", "postgresql+asyncpg")
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        command.upgrade(cfg, _BEFORE)
        dsn = sync_url.replace("postgresql+psycopg", "postgresql")
        yield cfg, dsn
    finally:
        container.stop()


def _waiting_on_a_lock(dsn: str, *, besides: int) -> bool:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND pid <> %s",
            (besides,),
        ).fetchone()
        return bool(row and row[0])


async def test_migration_builds_its_indexes_alongside_a_live_writer(
    database: tuple[Config, str],
) -> None:
    cfg, dsn = database
    with psycopg.connect(dsn) as writer:
        writer_pid = writer.info.backend_pid
        # The crawler's transaction has read the table (AccessShareLock) ...
        writer.execute("SELECT count(*) FROM bibliographic_records")

        migration = asyncio.create_task(asyncio.to_thread(command.upgrade, cfg, "head"))
        deadline = time.monotonic() + 30
        while not _waiting_on_a_lock(dsn, besides=writer_pid):
            assert time.monotonic() < deadline, "the migration never waited on the writer"
            assert not migration.done(), "the migration finished without waiting"
            await asyncio.sleep(0.1)

        # ... and now writes (RowExclusiveLock), then commits.
        writer.execute("UPDATE bibliographic_records SET title = title WHERE false")
        writer.commit()

    await asyncio.wait_for(migration, timeout=60)  # raises if Postgres killed it

    with psycopg.connect(dsn, autocommit=True) as conn:
        valid = dict(
            conn.execute(
                "SELECT c.relname, i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname LIKE 'ix_bibliographic_records_%%'"
            ).fetchall()
        )
    assert all(valid.get(name) is True for name in _NEW_INDEXES), valid
    assert "ix_bibliographic_records_pub_year" not in valid


async def test_migration_rebuilds_an_index_an_interrupted_build_left_invalid(
    database: tuple[Config, str],
) -> None:
    """A concurrent build that dies half-way (a failed deploy, a killed
    container) leaves the index behind marked INVALID. `IF NOT EXISTS` alone
    would accept it and the sort would never use it; the migration rebuilds it."""
    cfg, dsn = database
    await asyncio.to_thread(command.downgrade, cfg, _BEFORE)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "CREATE INDEX ix_bibliographic_records_title_titn ON bibliographic_records (title)"
        )
        conn.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = "
            "'ix_bibliographic_records_title_titn'::regclass"
        )

    await asyncio.to_thread(command.upgrade, cfg, "head")

    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i "
            "WHERE i.indexrelid = 'ix_bibliographic_records_title_titn'::regclass"
        ).fetchone()
    assert row is not None
    valid, definition = row
    assert valid is True
    assert "(title, titn)" in definition


async def test_migration_waits_for_a_build_still_running_in_another_session(
    database: tuple[Config, str],
) -> None:
    """Regression 2026-12-12: an index is also INVALID while another session is
    still building it. A migration cancelled at the deploy job's timeout lost
    its client, but its server session kept building the title index. The
    online phase took that index for a dead leftover and dropped it under the
    running build: `tuple concurrently updated`. The migration must wait for
    that build instead, and keep the index it produces."""
    cfg, dsn = database
    await asyncio.to_thread(command.downgrade, cfg, _BEFORE)

    with psycopg.connect(dsn) as writer:
        # A writer the other session's build has to wait for.
        writer.execute("UPDATE bibliographic_records SET title = title WHERE false")

        def _other_build() -> None:
            with psycopg.connect(dsn, autocommit=True) as conn:
                conn.execute(
                    "CREATE INDEX CONCURRENTLY ix_bibliographic_records_title_titn "
                    "ON bibliographic_records (title, titn)"
                )

        other = asyncio.create_task(asyncio.to_thread(_other_build))
        deadline = time.monotonic() + 30
        while _index_oid(dsn) is None:
            assert time.monotonic() < deadline, "the other build never started"
            await asyncio.sleep(0.1)
        building_oid = _index_oid(dsn)

        migration = asyncio.create_task(asyncio.to_thread(command.upgrade, cfg, "head"))
        await asyncio.sleep(2)  # let the migration find the INVALID index
        writer.commit()

    await asyncio.wait_for(other, timeout=60)
    await asyncio.wait_for(migration, timeout=60)  # raises on `tuple concurrently updated`

    assert _index_oid(dsn) == building_oid  # kept, not dropped and rebuilt


def _index_oid(dsn: str) -> int | None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT to_regclass('ix_bibliographic_records_title_titn')::oid"
        ).fetchone()
    return None if row is None or row[0] is None else int(row[0])
