"""Migration 0026: each copy's latest observed status, kept as a read model.

«Solo disponibles» needs, for every copy, its latest snapshot. Derived on the
fly from `availability_snapshots` (11.8M rows, 1.6 GB) the count ran ~5 min.
`copy_latest_status` holds one row per observed copy; an AFTER INSERT trigger
on the hypertable keeps it current whoever writes the snapshot (the crawler's
image may predate this code), and a newer observation always wins.

These tests pin the backfill, the trigger, a writer that commits while the
migration runs (the crawler never stops), and the downgrade.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BEFORE = "20261212_0025"
_REVISION = "20261212_0026"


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
        yield cfg, sync_url.replace("postgresql+psycopg", "postgresql")
    finally:
        container.stop()


@pytest.fixture
def copies(database: tuple[Config, str]) -> Iterator[tuple[UUID, UUID, UUID]]:
    """Three copies of one record, schema back on 0025 with no snapshots."""
    cfg, dsn = database
    command.downgrade(cfg, _BEFORE)
    ids = (uuid4(), uuid4(), uuid4())
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "TRUNCATE availability_snapshots, copies, bibliographic_records, branches CASCADE"
        )
        conn.execute("INSERT INTO branches (code, name) VALUES ('HU01', 'Huelva')")
        record = uuid4()
        conn.execute(
            "INSERT INTO bibliographic_records (id, titn, title, source_url, source_hash) "
            "VALUES (%s, 1, 'Cien años', 'https://example.test', %s)",
            (record, b"\x00" * 32),
        )
        for n, copy_id in enumerate(ids):
            conn.execute(
                "INSERT INTO copies (id, record_id, branch_code, barcode) "
                "VALUES (%s, %s, 'HU01', %s)",
                (copy_id, record, f"BC-{n}"),
            )
    return ids


def _snapshot(conn: psycopg.Connection, copy_id: UUID, ago: str, status: str) -> None:
    conn.execute(
        "INSERT INTO availability_snapshots (copy_id, observed_at, status) "
        f"VALUES (%s, now() - interval '{ago}', %s)",
        (copy_id, status),
    )


def _latest(dsn: str) -> dict[UUID, str]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute("SELECT copy_id, status FROM copy_latest_status").fetchall()
    return dict(rows)


def test_backfill_keeps_each_copys_latest_observation(
    database: tuple[Config, str], copies: tuple[UUID, UUID, UUID]
) -> None:
    cfg, dsn = database
    loaned_now, available_now, never_seen = copies
    with psycopg.connect(dsn, autocommit=True) as conn:
        _snapshot(conn, loaned_now, "3 days", "available")
        _snapshot(conn, loaned_now, "1 hour", "loaned")
        _snapshot(conn, available_now, "2 days", "loaned")
        _snapshot(conn, available_now, "5 minutes", "available")

    command.upgrade(cfg, _REVISION)

    assert _latest(dsn) == {loaned_now: "loaned", available_now: "available"}
    assert never_seen not in _latest(dsn)


def test_new_snapshots_keep_it_current_and_never_go_back_in_time(
    database: tuple[Config, str], copies: tuple[UUID, UUID, UUID]
) -> None:
    cfg, dsn = database
    copy_id, _, _ = copies
    command.upgrade(cfg, _REVISION)
    with psycopg.connect(dsn, autocommit=True) as conn:
        _snapshot(conn, copy_id, "1 hour", "loaned")
        assert _latest(dsn)[copy_id] == "loaned"
        _snapshot(conn, copy_id, "1 minute", "available")
        assert _latest(dsn)[copy_id] == "available"
        # A late-arriving older observation must not overwrite a newer one.
        _snapshot(conn, copy_id, "2 days", "reserved")
        assert _latest(dsn)[copy_id] == "available"
        # The crawler re-inserts with ON CONFLICT DO NOTHING; a skipped row is a no-op.
        conn.execute(
            "INSERT INTO availability_snapshots (copy_id, observed_at, status) "
            "SELECT copy_id, observed_at, 'unavailable' FROM availability_snapshots "
            "WHERE copy_id = %s ON CONFLICT DO NOTHING",
            (copy_id,),
        )
        assert _latest(dsn)[copy_id] == "available"


def _waiting_on_a_lock(dsn: str, *, besides: int) -> bool:
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND pid <> %s",
            (besides,),
        ).fetchone()
        return bool(row and row[0])


async def test_a_snapshot_committed_while_the_migration_runs_is_not_lost(
    database: tuple[Config, str], copies: tuple[UUID, UUID, UUID]
) -> None:
    """The crawler's insert is in flight when the migration starts: the backfill
    can't see it (uncommitted) and the trigger doesn't exist when it was
    written. The migration must still end up with it."""
    cfg, dsn = database
    copy_id, _, _ = copies
    with psycopg.connect(dsn) as writer:
        writer_pid = writer.info.backend_pid
        _snapshot(writer, copy_id, "1 minute", "loaned")

        migration = asyncio.create_task(asyncio.to_thread(command.upgrade, cfg, _REVISION))
        deadline = time.monotonic() + 30
        while not _waiting_on_a_lock(dsn, besides=writer_pid):
            assert time.monotonic() < deadline, "the migration never waited on the writer"
            assert not migration.done(), "the migration finished without waiting"
            await asyncio.sleep(0.1)
        writer.commit()

    await asyncio.wait_for(migration, timeout=60)
    assert _latest(dsn) == {copy_id: "loaned"}


def test_downgrade_removes_the_read_model_and_its_trigger(
    database: tuple[Config, str], copies: tuple[UUID, UUID, UUID]
) -> None:
    cfg, dsn = database
    copy_id, _, _ = copies
    command.upgrade(cfg, _REVISION)
    command.downgrade(cfg, _BEFORE)
    with psycopg.connect(dsn, autocommit=True) as conn:
        _snapshot(conn, copy_id, "1 minute", "loaned")  # no trigger left to fire
        assert conn.execute("SELECT to_regclass('copy_latest_status')").fetchone() == (None,)
