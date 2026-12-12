"""`SchemaMigrator` over Alembic: the scripts that ship in the image, and the database.

A revision is online when its module sets ``ONLINE = True`` (see
`ops.domain.migration_plan`). Upgrades go through `alembic.command.upgrade`, so
`alembic/env.py` runs exactly as it does for `alembic upgrade head`.
"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, pool

from bibliohack.ops.domain.migration_plan import PendingMigration


class AlembicMigrator:
    def __init__(self, *, config_path: str, database_url: str) -> None:
        self._config = Config(config_path)
        # alembic.ini says `script_location = alembic`, relative to the ini, not
        # to wherever the command happens to run.
        # (An absolute location survives the join unchanged.)
        location = Path(config_path).resolve().parent / (
            self._config.get_main_option("script_location") or "alembic"
        )
        self._config.set_main_option("script_location", str(location))
        self._database_url = database_url

    def pending(self) -> tuple[PendingMigration, ...]:
        engine = create_engine(self._database_url, poolclass=pool.NullPool)
        try:
            with engine.connect() as conn:
                current = MigrationContext.configure(conn).get_current_revision()
        finally:
            engine.dispose()
        script = ScriptDirectory.from_config(self._config)
        newest_first = list(script.iterate_revisions("head", current))
        return tuple(
            PendingMigration(
                revision=rev.revision, online=getattr(rev.module, "ONLINE", False) is True
            )
            for rev in reversed(newest_first)
        )

    def upgrade(self, target: str) -> None:
        command.upgrade(self._config, target)
