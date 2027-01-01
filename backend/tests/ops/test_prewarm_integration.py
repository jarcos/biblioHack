"""`bibliohack ops prewarm` and migration 0027 against a real timescale image."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from testcontainers.postgres import PostgresContainer
from typer.testing import CliRunner

from bibliohack.ops.infrastructure.postgres_prewarmer import PostgresPrewarmer
from bibliohack.ops.interfaces.cli import ops_app
from bibliohack.shared.infrastructure.db import make_engine, make_session_factory

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BACKEND = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = str(_BACKEND / "alembic.ini")


def _alembic() -> Config:
    cfg = Config(_ALEMBIC_INI)
    cfg.set_main_option("script_location", str(_BACKEND / "alembic"))
    return cfg


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    saved = {k: os.environ.get(k) for k in ("DATABASE_URL", "DATABASE_URL_SYNC")}
    try:
        sync_url = container.get_connection_url().replace(
            "postgresql+psycopg2", "postgresql+psycopg"
        )
        os.environ["DATABASE_URL_SYNC"] = sync_url
        os.environ["DATABASE_URL"] = sync_url.replace("postgresql+psycopg", "postgresql+asyncpg")
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        command.upgrade(_alembic(), "head")
        yield sync_url
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        container.stop()


def _extensions(dsn: str) -> set[str]:
    with psycopg.connect(dsn.replace("postgresql+psycopg", "postgresql")) as conn:
        return {row[0] for row in conn.execute("SELECT extname FROM pg_extension")}


def test_migration_0027_installs_pg_prewarm_and_its_downgrade_removes_it(dsn: str) -> None:
    assert "pg_prewarm" in _extensions(dsn)
    command.downgrade(_alembic(), "20261212_0026")
    try:
        assert "pg_prewarm" not in _extensions(dsn)
    finally:
        command.upgrade(_alembic(), "head")


async def test_the_adapter_reads_an_index_and_counts_its_blocks(dsn: str) -> None:
    from bibliohack.shared.infrastructure.settings import get_settings

    engine = make_engine(get_settings())
    try:
        async with make_session_factory(engine)() as session:
            blocks = await PostgresPrewarmer(session).prewarm("ix_bibrec_embedding_hnsw_half")
        assert blocks >= 1
    finally:
        await engine.dispose()


async def test_an_unknown_relation_is_a_lookup_error(dsn: str) -> None:
    from bibliohack.shared.infrastructure.settings import get_settings

    engine = make_engine(get_settings())
    try:
        async with make_session_factory(engine)() as session:
            with pytest.raises(LookupError, match="no_such_index"):
                await PostgresPrewarmer(session).prewarm("no_such_index")
    finally:
        await engine.dispose()


async def test_the_toast_index_is_found_by_its_table_and_read(dsn: str) -> None:
    from bibliohack.shared.infrastructure.settings import get_settings

    engine = make_engine(get_settings())
    try:
        async with make_session_factory(engine)() as session:
            prewarmer = PostgresPrewarmer(session)
            index = await prewarmer.toast_index_of("bibliographic_records")
            assert index.startswith("pg_toast.pg_toast_")
            assert await prewarmer.prewarm(index) >= 1
            with pytest.raises(LookupError, match="no_such_table"):
                await prewarmer.toast_index_of("no_such_table")
    finally:
        await engine.dispose()


def test_the_cli_prewarms_the_hot_indexes(dsn: str) -> None:
    result = CliRunner().invoke(ops_app, ["prewarm"])
    assert result.exit_code == 0, result.output
    assert "prewarmed ix_bibrec_embedding_hnsw_half" in result.output
    assert "pg_toast.pg_toast_" in result.output
