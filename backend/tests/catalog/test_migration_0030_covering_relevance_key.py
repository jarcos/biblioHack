"""Migration 0030 puts the score inside the primary key of `record_relevance`.

Keyword search reads the relevance of every record tied in rank. Each was a
random disk read of a 731 MB table (2027-01-01: 1,163 reads, 3.7 s for one
word). With the score in the index, the 130 MB index is all they read.
"""

from __future__ import annotations

import importlib.util
import os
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

_BEFORE = "20261213_0029"
_REVISION = "20270101_0030"
_BACKEND = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def database() -> Iterator[tuple[Config, str]]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        sync_url = container.get_connection_url().replace(
            "postgresql+psycopg2", "postgresql+psycopg"
        )
        cfg = Config(str(_BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(_BACKEND / "alembic"))
        os.environ["DATABASE_URL_SYNC"] = sync_url
        os.environ["DATABASE_URL"] = sync_url.replace("postgresql+psycopg", "postgresql+asyncpg")
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        command.upgrade(cfg, _REVISION)
        yield cfg, sync_url.replace("postgresql+psycopg", "postgresql")
    finally:
        container.stop()


def _primary_key(dsn: str) -> tuple[str, bool]:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT pg_get_constraintdef(c.oid), i.indisvalid FROM pg_constraint c "
            "JOIN pg_index i ON i.indexrelid = c.conindid "
            "WHERE c.conname = 'record_relevance_pkey'"
        ).fetchone()
    assert row is not None
    return row[0], row[1]


def _indexes(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT indexname FROM pg_indexes WHERE tablename = 'record_relevance'"
            )
        }


def test_it_is_left_to_the_online_phase() -> None:
    path = next((_BACKEND / "alembic" / "versions").glob("*_0030_*.py"))
    spec = importlib.util.spec_from_file_location("m0030", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.ONLINE is True


def test_the_primary_key_carries_the_score(database: tuple[Config, str]) -> None:
    _, dsn = database
    assert _primary_key(dsn) == ("PRIMARY KEY (record_id) INCLUDE (score)", True)
    assert _indexes(dsn) == {"record_relevance_pkey", "ix_record_relevance_score"}


def test_the_score_is_read_without_touching_the_table(database: tuple[Config, str]) -> None:
    _, dsn = database
    with psycopg.connect(dsn) as conn:
        conn.execute("SET enable_seqscan = off")
        conn.execute("SET enable_bitmapscan = off")
        plan = "\n".join(
            row[0]
            for row in conn.execute(
                "EXPLAIN SELECT score FROM record_relevance WHERE record_id = gen_random_uuid()"
            )
        )
    assert "Index Only Scan using record_relevance_pkey" in plan


def test_the_nightly_upsert_still_finds_its_conflict_key(database: tuple[Config, str]) -> None:
    _, dsn = database
    with psycopg.connect(dsn) as conn:
        record_id = conn.execute(
            "INSERT INTO bibliographic_records (id, titn, title, source_url, source_hash) "
            "VALUES (gen_random_uuid(), 1, 't', 'u', 'h') RETURNING id"
        ).fetchone()
        assert record_id is not None
        conn.execute(
            "INSERT INTO record_relevance (record_id, score) VALUES (%s, 0.7) "
            "ON CONFLICT (record_id) DO UPDATE SET score = EXCLUDED.score",
            record_id,
        )
        assert conn.execute("SELECT score FROM record_relevance").fetchall() == [(0.7,)]
        conn.rollback()


def test_a_leftover_from_an_interrupted_build_is_replaced(database: tuple[Config, str]) -> None:
    cfg, dsn = database
    command.downgrade(cfg, _BEFORE)
    assert _primary_key(dsn) == ("PRIMARY KEY (record_id)", True)
    with psycopg.connect(dsn) as conn:
        conn.execute("CREATE INDEX ux_record_relevance_record_score ON record_relevance (score)")
    command.upgrade(cfg, _REVISION)
    assert _primary_key(dsn) == ("PRIMARY KEY (record_id) INCLUDE (score)", True)
    assert _indexes(dsn) == {"record_relevance_pkey", "ix_record_relevance_score"}
