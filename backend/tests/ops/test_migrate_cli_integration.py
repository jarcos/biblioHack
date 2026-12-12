"""`bibliohack ops migrate` against a real database and the real Alembic scripts.

The deploy runs `--phase blocking` inside its job and starts `--phase online`
in a detached container. Migration 0025 (CONCURRENTLY index builds, longer than
the job's budget on production) is the first one marked online.
"""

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

from bibliohack.ops.application.ports import SchemaMigrator
from bibliohack.ops.domain.migration_plan import PendingMigration
from bibliohack.ops.infrastructure.alembic_migrator import AlembicMigrator
from bibliohack.ops.interfaces.cli import ops_app
from bibliohack.shared.infrastructure.schema_revision import EXPECTED_SCHEMA_REVISION

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BACKEND = Path(__file__).resolve().parents[2]
_ALEMBIC_INI = str(_BACKEND / "alembic.ini")


@pytest.fixture(scope="module")
def dsn() -> Iterator[str]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        sync_url = container.get_connection_url().replace(
            "postgresql+psycopg2", "postgresql+psycopg"
        )
        os.environ["DATABASE_URL_SYNC"] = sync_url
        os.environ["DATABASE_URL"] = sync_url.replace("postgresql+psycopg", "postgresql+asyncpg")
        from bibliohack.shared.infrastructure.settings import get_settings

        get_settings.cache_clear()
        cfg = Config(_ALEMBIC_INI)
        cfg.set_main_option("script_location", str(_BACKEND / "alembic"))
        command.upgrade(cfg, "20260716_0023")
        yield sync_url
    finally:
        container.stop()


def _revision(dsn: str) -> str:
    with psycopg.connect(dsn.replace("postgresql+psycopg", "postgresql")) as conn:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    assert row is not None
    return str(row[0])


def test_the_adapter_lists_pending_migrations_with_their_online_mark(dsn: str) -> None:
    migrator = AlembicMigrator(config_path=_ALEMBIC_INI, database_url=dsn)

    assert isinstance(migrator, SchemaMigrator)
    assert migrator.pending()[:2] == (
        PendingMigration("20260930_0024", online=False),
        PendingMigration("20261212_0025", online=True),
    )


def test_blocking_then_online_phase(dsn: str) -> None:
    runner = CliRunner()

    blocking = runner.invoke(ops_app, ["migrate", "--phase", "blocking", "--config", _ALEMBIC_INI])
    assert blocking.exit_code == 0, blocking.output
    assert "blocking: upgraded to 20260930_0024" in blocking.output
    assert "left to the online phase: 20261212_0025" in blocking.output
    assert _revision(dsn) == "20260930_0024"

    online = runner.invoke(ops_app, ["migrate", "--phase", "online", "--config", _ALEMBIC_INI])
    assert online.exit_code == 0, online.output
    # The online phase runs to head, blocking revisions after the online one included.
    assert _revision(dsn) == EXPECTED_SCHEMA_REVISION

    again = runner.invoke(ops_app, ["migrate", "--phase", "online", "--config", _ALEMBIC_INI])
    assert again.exit_code == 0, again.output
    assert "online: nothing to apply" in again.output
