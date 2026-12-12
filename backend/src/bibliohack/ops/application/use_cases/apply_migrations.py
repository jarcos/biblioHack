"""Apply one deploy phase of schema migrations (see `ops.domain.migration_plan`)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bibliohack.ops.domain.migration_plan import MigrationPhase, target_for

if TYPE_CHECKING:
    from bibliohack.ops.application.ports import SchemaMigrator


@dataclass(frozen=True, slots=True)
class MigrationRun:
    """What a phase did, as the deploy log shows it."""

    phase: MigrationPhase
    upgraded_to: str | None
    left_online: tuple[str, ...]

    @property
    def message(self) -> str:
        done = (
            f"upgraded to {self.upgraded_to}"
            if self.upgraded_to is not None
            else "nothing to apply"
        )
        left = (
            f"; left to the online phase: {', '.join(self.left_online)}" if self.left_online else ""
        )
        return f"{self.phase.value}: {done}{left}"


class ApplyMigrations:
    def __init__(self, migrator: SchemaMigrator) -> None:
        self._migrator = migrator

    def execute(self, phase: MigrationPhase) -> MigrationRun:
        pending = self._migrator.pending()
        target = target_for(phase, pending)
        if target is not None:
            self._migrator.upgrade(target)
        left: tuple[str, ...] = ()
        if phase is MigrationPhase.BLOCKING:
            applied = [m.revision for m in pending]
            cut = applied.index(target) + 1 if target is not None else 0
            left = tuple(applied[cut:])
        return MigrationRun(phase=phase, upgraded_to=target, left_online=left)
