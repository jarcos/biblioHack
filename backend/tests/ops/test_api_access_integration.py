"""The API's role against a real database: it works, and it can't destroy anything."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from psycopg import errors
from testcontainers.postgres import PostgresContainer
from typer.testing import CliRunner

from bibliohack.ops.domain.database_access import API_ACCESS
from bibliohack.ops.interfaces.cli import ops_app
from tests.api_role import API_PASSWORD, as_api, grant_api_access

if TYPE_CHECKING:
    from collections.abc import Iterator

pytestmark = pytest.mark.integration

_BACKEND = Path(__file__).resolve().parents[2]
_VARIABLES = ("DATABASE_URL", "DATABASE_URL_SYNC", "POSTGRES_API_PASSWORD")


def _clear_settings() -> None:
    from bibliohack.shared.infrastructure.settings import get_settings

    get_settings.cache_clear()


def _asyncpg(dsn: str) -> str:
    return dsn.replace("postgresql://", "postgresql+asyncpg://")


@pytest.fixture(scope="module")
def owner() -> Iterator[str]:
    """A plain `postgresql://` DSN of the owner, on a migrated and granted database."""
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    saved = {name: os.environ.get(name) for name in _VARIABLES}
    try:
        dsn = container.get_connection_url().replace("postgresql+psycopg2", "postgresql")
        os.environ["DATABASE_URL_SYNC"] = dsn.replace("postgresql://", "postgresql+psycopg://")
        os.environ["DATABASE_URL"] = _asyncpg(dsn)
        os.environ["POSTGRES_API_PASSWORD"] = API_PASSWORD
        _clear_settings()
        cfg = Config(str(_BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(_BACKEND / "alembic"))
        command.upgrade(cfg, "head")
        result = CliRunner().invoke(ops_app, ["grant-api-access"])
        assert result.exit_code == 0, result.output
        assert "bibliohack_api: reads every table, writes 8" in result.output
        assert API_PASSWORD not in result.output
        yield dsn
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        _clear_settings()
        container.stop()


@pytest.fixture
def api(owner: str) -> str:
    return as_api(owner)


@pytest.mark.parametrize(
    "statement",
    [
        "DROP TABLE bibliographic_records CASCADE",
        "DROP TABLE users CASCADE",
        "TRUNCATE shelf_entries",
        "ALTER TABLE users ADD COLUMN x int",
        "CREATE TABLE mine (id int)",
        "DELETE FROM bibliographic_records",
        "UPDATE copies SET is_active = false",
        "INSERT INTO alembic_version VALUES ('x')",
        "DELETE FROM availability_snapshots",
        "CREATE ROLE another",
        "COPY users TO PROGRAM 'cat'",
        "SET ROLE test",  # the owner, in the test container
    ],
)
def test_the_api_cannot_destroy_or_take_over(api: str, statement: str) -> None:
    with psycopg.connect(api) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement)


def test_the_role_has_no_special_attributes(owner: str) -> None:
    with psycopg.connect(owner) as conn:
        row = conn.execute(
            "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, "
            "rolbypassrls FROM pg_roles WHERE rolname = %s",
            (API_ACCESS.role,),
        ).fetchone()
    assert row == (True, False, False, False, False, False)


def test_it_reads_every_table_and_writes_only_the_readers(api: str) -> None:
    with psycopg.connect(api) as conn:
        tables = [
            row[0]
            for row in conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ]
        for table in tables:
            conn.execute(f'SELECT 1 FROM "{table}" LIMIT 1')
        writable = {
            table
            for table in tables
            if conn.execute(
                "SELECT has_table_privilege(%s, 'INSERT') OR has_table_privilege(%s, 'UPDATE') "
                "OR has_table_privilege(%s, 'DELETE')",
                (table, table, table),
            ).fetchone()
            == (True,)
        }
    assert writable == set(API_ACCESS.writable_tables)


def test_a_table_created_later_can_be_read_at_once(owner: str, api: str) -> None:
    with psycopg.connect(owner) as conn:
        conn.execute("CREATE TABLE from_a_later_migration (id int)")
    try:
        with psycopg.connect(api) as conn:
            assert conn.execute("SELECT count(*) FROM from_a_later_migration").fetchone() == (0,)
    finally:
        with psycopg.connect(owner) as conn:
            conn.execute("DROP TABLE from_a_later_migration")


async def test_granting_again_changes_the_password_and_takes_back_extra_rights(
    owner: str, api: str
) -> None:
    with psycopg.connect(owner) as conn:
        conn.execute("GRANT DELETE ON bibliographic_records TO bibliohack_api")
    rotated = "rotated-0123456789abcdef"
    try:
        await grant_api_access(_asyncpg(owner), password=rotated)
        with pytest.raises(psycopg.OperationalError):
            psycopg.connect(api)
        with (
            psycopg.connect(as_api(owner, password=rotated)) as conn,
            pytest.raises(errors.InsufficientPrivilege),
        ):
            conn.execute("DELETE FROM bibliographic_records")
    finally:
        await grant_api_access(_asyncpg(owner))


async def test_a_table_that_is_not_there_yet_is_reported_not_fatal(owner: str) -> None:
    with psycopg.connect(owner) as conn:
        conn.execute("ALTER TABLE recommendation_feedback RENAME TO hidden")
    try:
        report = await grant_api_access(_asyncpg(owner))
        assert report.missing == ("recommendation_feedback",)
    finally:
        with psycopg.connect(owner) as conn:
            conn.execute("ALTER TABLE hidden RENAME TO recommendation_feedback")
        await grant_api_access(_asyncpg(owner))


def test_without_a_password_the_command_fails_and_says_which(
    owner: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("POSTGRES_API_PASSWORD", "")
    _clear_settings()
    try:
        result = CliRunner().invoke(ops_app, ["grant-api-access"])
    finally:
        monkeypatch.undo()
        _clear_settings()
    assert result.exit_code == 1
    assert "POSTGRES_API_PASSWORD" in result.output
