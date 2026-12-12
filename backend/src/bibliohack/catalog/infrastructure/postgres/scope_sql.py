"""The record sets browse narrows to, in SQL: the reader's libraries and «disponible ahora».

One definition for every catalogue query (the read repository and the cube sources).


D-G (optimistic availability): a copy counts as on the shelf unless its LATEST
observed status keeps it out of circulation (loaned, reserved, unavailable).
Unknown and never-observed copies count as available — partial crawl coverage
shouldn't make every card look empty. A record is available when one of its
*active* copies is.

The latest status comes from the `copy_latest_status` read model (migration
0026), kept by a trigger on the snapshot hypertable. Never derive it from
`availability_snapshots` inside a request: 11.8M rows, 1.6 GB.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import func, select, union

from bibliohack.availability.domain.status import AvailabilityStatus
from bibliohack.availability.infrastructure.postgres.models import CopyLatestStatusModel
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.holdings.infrastructure.postgres.models import CopyModel

if TYPE_CHECKING:
    from collections.abc import Iterable
    from uuid import UUID

    from sqlalchemy import CompoundSelect
    from sqlalchemy.sql.elements import ColumnElement

    from bibliohack.catalog.domain.facet_cube import CubeScope

BLOCKING_STATUSES = (
    AvailabilityStatus.LOANED.value,
    AvailabilityStatus.RESERVED.value,
    AvailabilityStatus.UNAVAILABLE.value,
)


def copy_is_optimistically_available() -> ColumnElement[bool]:
    """The (correlated) `copies` row is on the shelf: one primary-key lookup."""
    latest_status = (
        select(CopyLatestStatusModel.status)
        .where(CopyLatestStatusModel.copy_id == CopyModel.id)
        .scalar_subquery()
    )
    return func.coalesce(latest_status, AvailabilityStatus.UNKNOWN.value).notin_(BLOCKING_STATUSES)


def record_is_available(branch_code: str | None = None) -> ColumnElement[bool]:
    """The (correlated) record has an active copy on the shelf — at `branch_code`
    when given ("available at MY library"), anywhere in the network otherwise."""
    copy_on_the_shelf = select(CopyModel.id).where(
        CopyModel.record_id == BibliographicRecordModel.id,
        CopyModel.is_active.is_(True),
        copy_is_optimistically_available(),
    )
    if branch_code is not None:
        copy_on_the_shelf = copy_on_the_shelf.where(CopyModel.branch_code == branch_code)
    return copy_on_the_shelf.exists()


def conditions_for(scope: CubeScope) -> list[ColumnElement[bool]]:
    """`scope` as WHERE conditions on `bibliographic_records`."""
    conditions: list[ColumnElement[bool]] = []
    if scope.library_branch_codes is not None:
        conditions.append(held_in(sorted(scope.library_branch_codes)))
    if scope.available_only:
        conditions.append(record_is_available(scope.available_at))
    return conditions


def unavailable_records() -> CompoundSelect[tuple[UUID]]:
    """Ids of the records with no copy on the shelf anywhere (~35k of 1.7M).

    Built from the two small sides instead of testing 1.7M records: records
    with no active copy at all, and records whose every active copy is
    blocked. The second starts from the blocked copies (a partial index,
    ~170k rows) and keeps the records where they are all the active copies.
    """
    no_active_copy = select(BibliographicRecordModel.id.label("record_id")).where(
        ~select(CopyModel.id)
        .where(
            CopyModel.record_id == BibliographicRecordModel.id,
            CopyModel.is_active.is_(True),
        )
        .exists()
    )
    sibling = CopyModel.__table__.alias("sibling")
    active_copies_of_record = (
        select(func.count())
        .where(sibling.c.record_id == CopyModel.record_id, sibling.c.is_active.is_(True))
        .scalar_subquery()
    )
    every_active_copy_blocked = (
        select(CopyModel.record_id)
        .join(CopyLatestStatusModel, CopyLatestStatusModel.copy_id == CopyModel.id)
        .where(
            CopyLatestStatusModel.status.in_(BLOCKING_STATUSES),
            CopyModel.is_active.is_(True),
        )
        .group_by(CopyModel.record_id)
        .having(func.count() == active_copies_of_record)
    )
    return union(no_active_copy, every_active_copy_blocked)


def held_in(branch_codes: Iterable[str]) -> ColumnElement[bool]:
    """The (correlated) record has an *active* copy in one of `branch_codes`."""
    return (
        select(CopyModel.id)
        .where(
            CopyModel.record_id == BibliographicRecordModel.id,
            CopyModel.is_active.is_(True),
            CopyModel.branch_code.in_(list(branch_codes)),
        )
        .exists()
    )
