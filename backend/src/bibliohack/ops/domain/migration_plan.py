"""How far each deploy phase takes the schema.

A migration is *online* when it only does work that never blocks the API
(index builds CONCURRENTLY), so it is allowed to outlive the deploy job. Its
module says so with ``ONLINE = True``. The deploy runs two phases:

- BLOCKING, inside the job: every pending migration up to, not including, the
  first online one. Code that needs a regular migration never starts without
  it.
- ONLINE, in a detached container: from there to the head, with no time
  budget. Only started when there is an online migration to run.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence


class MigrationPhase(StrEnum):
    BLOCKING = "blocking"
    ONLINE = "online"


@dataclass(frozen=True, slots=True)
class PendingMigration:
    """A migration the database hasn't applied yet."""

    revision: str
    online: bool

    def __post_init__(self) -> None:
        if not self.revision:
            msg = "a pending migration needs a revision"
            raise ValueError(msg)


def target_for(phase: MigrationPhase, pending: Sequence[PendingMigration]) -> str | None:
    """The revision `phase` upgrades to, or None when it has nothing to do.

    `pending` is in application order (oldest first).
    """
    first_online = next((i for i, m in enumerate(pending) if m.online), None)
    if phase is MigrationPhase.BLOCKING:
        before = pending if first_online is None else pending[:first_online]
        return before[-1].revision if before else None
    return pending[-1].revision if first_online is not None else None
