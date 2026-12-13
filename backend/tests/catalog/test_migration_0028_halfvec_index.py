"""Migration 0028 builds a half-precision HNSW index next to the full one.

2026-12-13: a new semantic search touched ~23k pages of the 4.8 GB float
index, half of them outside the 2 GB of shared_buffers (one 1024-float vector
per 8 KB page), 1.4-3.5 s. `embedding::halfvec(1024)` halves every vector, so
the index fits the cache, and an expression index needs no table rewrite (the
embedding backfill writes the table all day). Phase 1 only builds it,
concurrently, in the online phase; the queries move to it, and the float index
goes, in the next revision, once production has it.
"""

from __future__ import annotations

import importlib.util
import math
import os
import random
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BEFORE = "20261212_0027"
_REVISION = "20261213_0028"
_HALF = "ix_bibrec_embedding_hnsw_half"
_FULL = "ix_bibrec_embedding_hnsw"
_BACKEND = Path(__file__).resolve().parents[2]


def _vector(rng: random.Random) -> str:
    values = [rng.gauss(0, 1) for _ in range(1024)]
    norm = math.sqrt(sum(v * v for v in values))
    return "[" + ",".join(f"{v / norm:.6f}" for v in values) + "]"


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
        command.upgrade(cfg, _BEFORE)
        dsn = sync_url.replace("postgresql+psycopg", "postgresql")
        rng = random.Random(28)
        with psycopg.connect(dsn) as conn:
            for titn in range(1, 41):
                conn.execute(
                    "INSERT INTO bibliographic_records (id, titn, title, source_url, source_hash, "
                    "embedding) VALUES (%s, %s, %s, 'https://e.test', %s, %s)",
                    (uuid4(), titn, f"T{titn}", titn.to_bytes(32, "big"), _vector(rng)),
                )
        command.upgrade(cfg, _REVISION)
        yield cfg, dsn
    finally:
        container.stop()


def _index(dsn: str, name: str) -> tuple[bool, str] | None:
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = %s",
            (name,),
        ).fetchone()
    return None if row is None else (bool(row[0]), str(row[1]))


def test_it_is_left_to_the_online_phase() -> None:
    path = next((_BACKEND / "alembic" / "versions").glob("*_0028_*.py"))
    spec = importlib.util.spec_from_file_location("m0028", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.ONLINE is True


def test_the_half_index_is_built_valid_on_the_halfvec_expression(
    database: tuple[Config, str],
) -> None:
    _, dsn = database
    index = _index(dsn, _HALF)
    assert index is not None
    valid, definition = index
    assert valid
    assert "hnsw" in definition
    assert "halfvec(1024)" in definition
    assert "halfvec_cosine_ops" in definition


def test_the_float_index_stays_until_the_queries_move(database: tuple[Config, str]) -> None:
    _, dsn = database
    assert _index(dsn, _FULL) is not None


def test_a_halfvec_knn_walks_the_half_index(database: tuple[Config, str]) -> None:
    _, dsn = database
    with psycopg.connect(dsn) as conn:
        conn.execute("SET enable_seqscan = off")
        probe = conn.execute(
            "SELECT embedding::text FROM bibliographic_records WHERE titn = 1"
        ).fetchone()
        assert probe is not None
        plan = "\n".join(
            row[0]
            for row in conn.execute(
                "EXPLAIN SELECT id FROM bibliographic_records "
                "ORDER BY embedding::halfvec(1024) <=> %s::halfvec(1024) LIMIT 5",
                (probe[0],),
            )
        )
    assert _HALF in plan, plan


def test_a_dead_concurrent_build_is_dropped_and_rebuilt(database: tuple[Config, str]) -> None:
    cfg, dsn = database
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = %s::regclass", (_HALF,)
        )
    command.downgrade(cfg, _BEFORE)
    assert _index(dsn, _HALF) is None
    command.upgrade(cfg, _BEFORE)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            f"CREATE INDEX {_HALF} ON bibliographic_records USING hnsw "
            "((embedding::halfvec(1024)) halfvec_cosine_ops)"
        )
        conn.execute(
            "UPDATE pg_index SET indisvalid = false WHERE indexrelid = %s::regclass", (_HALF,)
        )
    command.upgrade(cfg, _REVISION)
    index = _index(dsn, _HALF)
    assert index is not None
    assert index[0], "the leftover invalid index was accepted instead of rebuilt"
