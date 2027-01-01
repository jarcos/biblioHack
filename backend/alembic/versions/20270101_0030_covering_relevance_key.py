"""Put the score inside the primary key of `record_relevance`.

Every search breaks its ties by relevance, so it reads the score of each record
tied in rank. On the NAS each was a random disk read of a 731 MB table that
doesn't fit in memory: 1,163 reads and 3.7 s for one word (2027-01-01). With
the score in the index, Postgres answers from the index alone, 130 MB.

The covering index replaces the primary key's instead of adding a third one, so
the nightly recompute writes as many indexes as before. An index-only scan needs
the visibility map: the recompute rewrites every row at 04:00 and autovacuum
restores the map minutes later.

The index is built CONCURRENTLY and then swapped in one statement. The swap needs
a moment of exclusive access: with `lock_timeout` it gives up rather than queue
every search behind it, and the next deploy tries again. The index is loaded into
memory here because the deploy's `ops prewarm` runs before the online phase.

This revision moves `EXPECTED_SCHEMA_REVISION`: rebuild the crawler once the
online phase has finished.

Revision ID: 20270101_0030
Revises: 20261213_0029
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20270101_0030"
down_revision: str | Sequence[str] | None = "20261213_0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONLINE = True

_NEW = "ux_record_relevance_record_score"


def _replace_primary_key(columns: str) -> None:
    with op.get_context().autocommit_block():
        # What an interrupted build leaves behind is invalid.
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_NEW}")
        op.execute(f"CREATE UNIQUE INDEX CONCURRENTLY {_NEW} ON record_relevance {columns}")
        op.execute("SET lock_timeout = '10s'")
        op.execute(
            "ALTER TABLE record_relevance DROP CONSTRAINT record_relevance_pkey, "
            f"ADD CONSTRAINT record_relevance_pkey PRIMARY KEY USING INDEX {_NEW}"
        )
        op.execute("RESET lock_timeout")


def upgrade() -> None:
    _replace_primary_key("(record_id) INCLUDE (score)")
    op.execute("SELECT pg_prewarm('record_relevance_pkey', 'buffer')")


def downgrade() -> None:
    _replace_primary_key("(record_id)")
