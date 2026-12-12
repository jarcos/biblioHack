"""ApplyMigrations: one deploy phase, applied through the SchemaMigrator port."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from bibliohack.ops.application.use_cases.apply_migrations import ApplyMigrations
from bibliohack.ops.domain.migration_plan import MigrationPhase, PendingMigration

if TYPE_CHECKING:
    from bibliohack.ops.application.ports import SchemaMigrator


class _Migrator:
    def __init__(self, *pending: PendingMigration) -> None:
        self._pending = pending
        self.upgrades: list[str] = []

    def pending(self) -> tuple[PendingMigration, ...]:
        return self._pending

    def upgrade(self, target: str) -> None:
        self.upgrades.append(target)


def _apply(migrator: _Migrator, phase: MigrationPhase) -> str:
    return ApplyMigrations(cast("SchemaMigrator", migrator)).execute(phase).message


def test_blocking_phase_upgrades_to_just_before_the_online_migration() -> None:
    migrator = _Migrator(
        PendingMigration("0026", online=False), PendingMigration("0027", online=True)
    )

    message = _apply(migrator, MigrationPhase.BLOCKING)

    assert migrator.upgrades == ["0026"]
    assert message == "blocking: upgraded to 0026; left to the online phase: 0027"


def test_blocking_phase_with_only_regular_migrations() -> None:
    migrator = _Migrator(PendingMigration("0026", online=False))

    message = _apply(migrator, MigrationPhase.BLOCKING)

    assert migrator.upgrades == ["0026"]
    assert message == "blocking: upgraded to 0026"


def test_online_phase_upgrades_to_the_head() -> None:
    migrator = _Migrator(
        PendingMigration("0027", online=True), PendingMigration("0028", online=False)
    )

    message = _apply(migrator, MigrationPhase.ONLINE)

    assert migrator.upgrades == ["0028"]
    assert message == "online: upgraded to 0028"


def test_a_phase_with_nothing_to_do_touches_nothing() -> None:
    migrator = _Migrator(PendingMigration("0027", online=True))

    message = _apply(migrator, MigrationPhase.BLOCKING)

    assert migrator.upgrades == []
    assert message == "blocking: nothing to apply; left to the online phase: 0027"
    assert _apply(_Migrator(), MigrationPhase.ONLINE) == "online: nothing to apply"
