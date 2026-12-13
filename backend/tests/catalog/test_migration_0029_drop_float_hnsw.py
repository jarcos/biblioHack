"""Migration 0029 drops the float HNSW index once the queries walk the half one.

Every KNN orders by `embedding::halfvec(1024) <=> …` (knn_sql.py), so the float
index only costs: 4.8 GB of disk and cache, and a second graph insert on every
embedding the backfill writes.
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

_BEFORE = "20261213_0028"
_REVISION = "20261213_0029"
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


def _hnsw_indexes(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        return {
            row[0]
            for row in conn.execute(
                "SELECT indexname FROM pg_indexes WHERE indexdef ILIKE '%USING hnsw%'"
            )
        }


def test_it_is_left_to_the_online_phase() -> None:
    path = next((_BACKEND / "alembic" / "versions").glob("*_0029_*.py"))
    spec = importlib.util.spec_from_file_location("m0029", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.ONLINE is True


def test_only_the_half_index_is_left(database: tuple[Config, str]) -> None:
    _, dsn = database
    assert _hnsw_indexes(dsn) == {"ix_bibrec_embedding_hnsw_half"}


def test_the_downgrade_brings_the_float_index_back(database: tuple[Config, str]) -> None:
    cfg, dsn = database
    command.downgrade(cfg, _BEFORE)
    try:
        assert _hnsw_indexes(dsn) == {"ix_bibrec_embedding_hnsw", "ix_bibrec_embedding_hnsw_half"}
    finally:
        command.upgrade(cfg, _REVISION)
