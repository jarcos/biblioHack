"""Indexes that serve the /browse title and newest sorts (launch blocker, card 1).

With the facet scans gone (240cd86), the title sort still read and sorted the
whole 1.7M-row catalogue to return 24 rows: there was no index on `title`.
Newest had the same shape: `ix_bibliographic_records_pub_year` (ASC NULLS
LAST) can't produce `pub_year DESC NULLS LAST, titn DESC`.

- `ix_bibliographic_records_title_titn (title, titn)` serves `ORDER BY title,
  titn` (the default collation, same as the ORDER BY).
- `ix_bibliographic_records_newest (pub_year DESC NULLS LAST, titn DESC)`
  serves the newest sort and *replaces* `ix_bibliographic_records_pub_year`:
  its leading column answers the same `pub_year` range filters, and every index
  on this row is paid on each embedding write (the backfill's bottleneck), so
  the net is one index more, not two.

**Built CONCURRENTLY, outside the migration transaction.** The first deploy
of this revision (plain CREATE INDEX, then DROP INDEX, in one transaction) died
with `deadlock detected`: the CREATE held a ShareLock on the table, the DROP
needed AccessExclusiveLock, and a crawler transaction that had read the table
was waiting to write. The embedding backfill writes this table all day, so
here every statement runs in an autocommit block with CONCURRENTLY, which never
blocks writers (it waits for them instead). An interrupted concurrent build
leaves an INVALID index that `IF NOT EXISTS` would accept, so a leftover
invalid index is dropped and rebuilt, unless another session is still
building it: then the migration waits for that build. The builds scan the table twice, which
takes minutes on the NAS. The API keeps serving meanwhile.

This revision moves `EXPECTED_SCHEMA_REVISION`: rebuild the crawler right
after the deploy (AGENTS.md, «Deploy traps»).

Revision ID: 20261212_0025
Revises: 20260930_0024
Create Date: 2026-12-12
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20261212_0025"
down_revision: str | Sequence[str] | None = "20260930_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Index builds only (CONCURRENTLY, never blocking the API): the deploy leaves
# this revision to the detached online phase (`bibliohack ops migrate`).
ONLINE = True

_TITLE = "ix_bibliographic_records_title_titn"
_NEWEST = "ix_bibliographic_records_newest"
_OLD_PUB_YEAR = "ix_bibliographic_records_pub_year"

# How often to look again while another session builds the same index.
_POLL_SECONDS = 2.0

_DEFINITIONS = {
    _TITLE: "(title, titn)",
    _NEWEST: "(pub_year DESC NULLS LAST, titn DESC)",
    _OLD_PUB_YEAR: "(pub_year)",
}


def _build(name: str) -> None:
    # An index is INVALID both when a concurrent build died half-way and while
    # one is still running in another session. 2026-12-12: a migration
    # cancelled at the deploy job's timeout lost its client but kept building
    # in the server, and dropping its index under it failed the online phase
    # (`tuple concurrently updated`). Wait for a live build; drop a dead one.
    while _being_built(name):
        time.sleep(_POLL_SECONDS)
    if _validity(name) is False:
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
    op.execute(
        f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {name} "
        f"ON bibliographic_records {_DEFINITIONS[name]}"
    )


def _validity(name: str) -> bool | None:
    """True/False for an existing index, None when there is none."""
    result: bool | None = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :name"
            ),
            {"name": name},
        )
        .scalar()
    )
    return result


def _being_built(name: str) -> bool:
    """Whether another session is building this index right now."""
    return bool(
        op.get_bind()
        .execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_stat_progress_create_index "
                "WHERE index_relid = to_regclass(:name))"
            ),
            {"name": name},
        )
        .scalar()
    )


def upgrade() -> None:
    with op.get_context().autocommit_block():
        _build(_TITLE)
        _build(_NEWEST)
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_OLD_PUB_YEAR}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        _build(_OLD_PUB_YEAR)
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NEWEST}")
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_TITLE}")
