"""Ports of the ops context: where health facts come from and where they go.

Runtime-checkable so a test can assert each adapter still satisfies its port.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from datetime import datetime

    from bibliohack.ops.domain.database_access import DatabaseAccess
    from bibliohack.ops.domain.health import CursorProgress
    from bibliohack.ops.domain.migration_plan import PendingMigration


@runtime_checkable
class SchemaRevisionReader(Protocol):
    """The Alembic revision the database is on."""

    async def schema_revision(self) -> str | None:
        """The database's revision, or None when it has none (or it can't be read)."""
        ...


@runtime_checkable
class HealthReader(SchemaRevisionReader, Protocol):
    """Read-only health facts about the crawler plane. Each one fails soft to "unknown"."""

    async def last_availability_snapshot_at(self) -> datetime | None: ...

    async def last_relevance_update_at(self) -> datetime | None: ...

    async def scrape_failures_since(self, since: datetime) -> int | None: ...

    async def discovery_cursors(self) -> list[CursorProgress]: ...

    async def record_counts(self) -> tuple[int, int] | None:
        """(records, records with an embedding). Expensive: a full scan."""
        ...


@runtime_checkable
class MetricsFile(Protocol):
    """The file Prometheus reads (node-exporter textfile collector)."""

    def read(self) -> str | None:
        """Its current content, or None if it doesn't exist."""
        ...

    def write(self, content: str) -> None: ...


@runtime_checkable
class SchemaMigrator(Protocol):
    """The database schema's migrations: what is pending, and applying them."""

    def pending(self) -> tuple[PendingMigration, ...]:
        """Migrations not applied yet, oldest first."""
        ...

    def upgrade(self, target: str) -> None:
        """Apply every pending migration up to and including `target`."""
        ...


@runtime_checkable
class RelationPrewarmer(Protocol):
    """Reads a table or index into memory ahead of the requests that need it."""

    async def prewarm(self, relation: str) -> int:
        """Blocks read. Raises LookupError when `relation` doesn't exist."""
        ...

    async def toast_index_of(self, table: str) -> str:
        """Name of the index of `table`'s TOAST. Raises LookupError without one."""
        ...


@runtime_checkable
class AccessGranter(Protocol):
    """Gives a database role exactly the rights of a policy."""

    async def grant(self, access: DatabaseAccess, *, password: str) -> tuple[str, ...]:
        """Create or correct the role. Returns the writable tables that don't exist yet."""
        ...
