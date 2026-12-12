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

**Operational note (production-size table).** Inside the deploy transaction
each build holds a write lock on `bibliographic_records` while it runs (reads
are unaffected). To avoid that, pre-build them concurrently on the NAS before
deploying; the ``IF NOT EXISTS`` below then makes the builds no-ops:

    CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_bibliographic_records_title_titn
        ON bibliographic_records (title, titn);
    CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_bibliographic_records_newest
        ON bibliographic_records (pub_year DESC NULLS LAST, titn DESC);

This revision moves `EXPECTED_SCHEMA_REVISION`: rebuild the crawler right
after the deploy (AGENTS.md, «Deploy traps»).

Revision ID: 20261212_0025
Revises: 20260930_0024
Create Date: 2026-12-12
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20261212_0025"
down_revision: str | Sequence[str] | None = "20260930_0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TITLE = "ix_bibliographic_records_title_titn"
_NEWEST = "ix_bibliographic_records_newest"
_OLD_PUB_YEAR = "ix_bibliographic_records_pub_year"


def upgrade() -> None:
    op.execute(f"CREATE INDEX IF NOT EXISTS {_TITLE} ON bibliographic_records (title, titn)")
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_NEWEST} "
        "ON bibliographic_records (pub_year DESC NULLS LAST, titn DESC)"
    )
    op.execute(f"DROP INDEX IF EXISTS {_OLD_PUB_YEAR}")


def downgrade() -> None:
    op.execute(f"CREATE INDEX IF NOT EXISTS {_OLD_PUB_YEAR} ON bibliographic_records (pub_year)")
    op.execute(f"DROP INDEX IF EXISTS {_NEWEST}")
    op.execute(f"DROP INDEX IF EXISTS {_TITLE}")
