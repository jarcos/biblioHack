"""Which pending migrations the deploy applies, and which it leaves to run online.

2026-12-12: migration 0025 built two indexes CONCURRENTLY on the 1.7M-row
catalogue. That takes longer than the deploy job's 25-minute budget, and the
job was cancelled mid-build. A migration marked online (index builds that never
block the API) runs in a detached container instead. The deploy applies
everything before it, so code that needs a regular migration never starts on a
schema without it.
"""

from __future__ import annotations

import pytest

from bibliohack.ops.domain.migration_plan import MigrationPhase, PendingMigration, target_for

_REGULAR_A = PendingMigration(revision="0026", online=False)
_REGULAR_B = PendingMigration(revision="0027", online=False)
_ONLINE = PendingMigration(revision="0028", online=True)
_REGULAR_AFTER = PendingMigration(revision="0029", online=False)


def test_with_nothing_pending_neither_phase_has_work() -> None:
    assert target_for(MigrationPhase.BLOCKING, ()) is None
    assert target_for(MigrationPhase.ONLINE, ()) is None


def test_blocking_phase_applies_everything_when_nothing_is_online() -> None:
    assert target_for(MigrationPhase.BLOCKING, (_REGULAR_A, _REGULAR_B)) == "0027"


def test_blocking_phase_stops_right_before_the_first_online_migration() -> None:
    pending = (_REGULAR_A, _REGULAR_B, _ONLINE, _REGULAR_AFTER)
    assert target_for(MigrationPhase.BLOCKING, pending) == "0027"


def test_blocking_phase_has_no_work_when_an_online_migration_is_next() -> None:
    assert target_for(MigrationPhase.BLOCKING, (_ONLINE, _REGULAR_AFTER)) is None


def test_online_phase_runs_to_the_last_pending_migration() -> None:
    assert target_for(MigrationPhase.ONLINE, (_ONLINE, _REGULAR_AFTER)) == "0029"


def test_online_phase_leaves_plain_migrations_to_the_deploy() -> None:
    """Without an online migration pending, nothing has to outlive the deploy."""
    assert target_for(MigrationPhase.ONLINE, (_REGULAR_A,)) is None


def test_a_pending_migration_needs_a_revision() -> None:
    with pytest.raises(ValueError, match="revision"):
        PendingMigration(revision="", online=False)
