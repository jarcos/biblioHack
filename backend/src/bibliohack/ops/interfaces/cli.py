"""`bibliohack ops …` — crawler-plane health for the monitoring stack.

bibliohack ops check-schema                         # exit 3 on schema drift
bibliohack ops health-metrics --out /textfile/bibliohack.prom
bibliohack ops migrate --phase blocking|online      # the deploy's two migration phases
bibliohack ops prewarm                              # read the hot indexes into memory
bibliohack ops grant-api-access                     # the API's database role, as the owner
"""

from __future__ import annotations

import asyncio
from pathlib import Path  # noqa: TC003 (typer reads the option annotation at runtime)
from typing import TYPE_CHECKING

import typer

from bibliohack.ops.application.use_cases.apply_migrations import ApplyMigrations
from bibliohack.ops.application.use_cases.check_schema_revision import CheckSchemaRevision
from bibliohack.ops.application.use_cases.grant_api_access import GrantApiAccess
from bibliohack.ops.application.use_cases.prewarm_hot_indexes import (
    TABLES_WITH_HOT_TOAST_INDEX,
    PrewarmHotIndexes,
    hot_relations,
)
from bibliohack.ops.application.use_cases.publish_health_metrics import PublishHealthMetrics
from bibliohack.ops.domain.migration_plan import MigrationPhase  # noqa: TC001 (typer reads it)
from bibliohack.ops.infrastructure.alembic_migrator import AlembicMigrator
from bibliohack.ops.infrastructure.postgres_access_granter import PostgresAccessGranter
from bibliohack.ops.infrastructure.postgres_health_reader import PostgresHealthReader
from bibliohack.ops.infrastructure.postgres_prewarmer import PostgresPrewarmer
from bibliohack.ops.infrastructure.textfile import TextfileMetricsFile
from bibliohack.shared.infrastructure import transactional_session
from bibliohack.shared.infrastructure.schema_revision import EXPECTED_SCHEMA_REVISION
from bibliohack.shared.infrastructure.settings import get_settings

if TYPE_CHECKING:
    from bibliohack.ops.application.use_cases.check_schema_revision import SchemaCheck
    from bibliohack.ops.application.use_cases.grant_api_access import GrantReport
    from bibliohack.ops.application.use_cases.prewarm_hot_indexes import PrewarmReport
    from bibliohack.ops.domain.health import CrawlerHealth

# Distinct from 1 (a job's own failure) so run-job.sh can tell "refused" apart.
SCHEMA_DRIFT_EXIT_CODE = 3

ops_app = typer.Typer(
    no_args_is_help=True, help="Crawler-plane health checks, metrics and schema migrations."
)


@ops_app.command("check-schema")
def check_schema() -> None:
    """Exit 3 when the database isn't on the Alembic revision this image expects."""
    result = asyncio.run(_check_schema())
    if not result.ok:
        typer.echo(typer.style(result.message, fg=typer.colors.RED), err=True)
        raise typer.Exit(code=SCHEMA_DRIFT_EXIT_CODE)
    typer.echo(result.message)


async def _check_schema() -> SchemaCheck:
    async with transactional_session() as session:
        return await CheckSchemaRevision(
            reader=PostgresHealthReader(session), expected=EXPECTED_SCHEMA_REVISION
        ).execute()


@ops_app.command("health-metrics")
def health_metrics(
    out: Path = typer.Option(
        ...,
        "--out",
        envvar="BIBLIOHACK_METRICS_FILE",
        help="Textfile for node-exporter (must already exist and be writable).",
    ),
) -> None:
    """Write the crawler's health metrics for Prometheus (node-exporter textfile)."""
    health = asyncio.run(_publish(out))
    drift = "DRIFT" if health.schema_drift else "ok"
    typer.echo(f"health metrics written to {out} (schema {drift})")


async def _publish(out: Path) -> CrawlerHealth:
    async with transactional_session() as session:
        return await PublishHealthMetrics(
            reader=PostgresHealthReader(session),
            metrics_file=TextfileMetricsFile(out),
            expected_schema_revision=EXPECTED_SCHEMA_REVISION,
        ).execute()


@ops_app.command("migrate")
def migrate(
    phase: MigrationPhase = typer.Option(
        ..., "--phase", help="'blocking' (inside the deploy job) or 'online' (detached)."
    ),
    config: str = typer.Option("alembic.ini", "--config", help="Path to alembic.ini."),
) -> None:
    """Apply one deploy phase of the pending schema migrations.

    `blocking` stops right before the first migration marked ``ONLINE = True``;
    `online` runs from there to the head and does nothing when no online
    migration is pending.
    """
    migrator = AlembicMigrator(config_path=config, database_url=get_settings().database_url_sync)
    typer.echo(ApplyMigrations(migrator).execute(phase).message)


@ops_app.command("prewarm")
def prewarm() -> None:
    """Read the indexes requests can't afford to miss (the vector index) into memory.

    The deploy runs it after the migrations; exit 1 if any of them failed.
    """
    report = asyncio.run(_prewarm())
    if not report.ok:
        typer.echo(typer.style(report.message, fg=typer.colors.RED), err=True)
        raise typer.Exit(code=1)
    typer.echo(report.message)


async def _prewarm() -> PrewarmReport:
    async with transactional_session() as session:
        relations = hot_relations(include_catalogue_heap=get_settings().prewarm_catalogue_heap)
        return await PrewarmHotIndexes(
            PostgresPrewarmer(session),
            relations=relations,
            toast_indexes_of=TABLES_WITH_HOT_TOAST_INDEX,
        ).execute()


@ops_app.command("grant-api-access")
def grant_api_access(
    password: str = typer.Option(
        "",
        envvar="POSTGRES_API_PASSWORD",
        show_default=False,
        help="The role's password. Pass it in the environment, not as an argument.",
    ),
) -> None:
    """Create or correct the role the API connects with. Needs the owner's credentials.

    To change the password, edit POSTGRES_API_PASSWORD and run this again.
    """
    try:
        report = asyncio.run(_grant_api_access(password))
    except ValueError as error:
        typer.echo(typer.style(str(error), fg=typer.colors.RED), err=True)
        raise typer.Exit(code=1) from error
    typer.echo(report.message)


async def _grant_api_access(password: str) -> GrantReport:
    async with transactional_session() as session:
        granter = PostgresAccessGranter(await session.connection())
        return await GrantApiAccess(granter).execute(password)
