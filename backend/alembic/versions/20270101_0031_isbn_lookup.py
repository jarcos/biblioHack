"""Index the ISBNs by ISBN.

The primary key of `isbns` is (record_id, isbn), so finding who else has an ISBN
read the whole table. A list of books now asks that for its covers: the ISBN of a
collection is on every volume, and brought one volume's cover to all of them.
Matching a shelf by ISBN gains from it too.

With the record in the index, the question is answered from the index alone.

This revision moves `EXPECTED_SCHEMA_REVISION`: rebuild the crawler once the
online phase has finished.

Revision ID: 20270101_0031
Revises: 20270101_0030
Create Date: 2027-01-01
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20270101_0031"
down_revision: str | Sequence[str] | None = "20270101_0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONLINE = True

_INDEX = "ix_isbns_isbn_record"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        # What an interrupted build leaves behind is invalid.
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
        op.execute(f"CREATE INDEX CONCURRENTLY {_INDEX} ON isbns (isbn, record_id)")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_INDEX}")
