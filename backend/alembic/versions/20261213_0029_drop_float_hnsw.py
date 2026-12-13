"""Drop the float HNSW index: every KNN walks the half one (phase 2 of 0028).

Every KNN now orders by `embedding::halfvec(1024) <=> …` (knn_sql.py), so the
float index only costs: 4.8 GB of disk and cache, and a second graph insert on
every embedding the backfill writes. Dropped CONCURRENTLY, in the online phase:
a plain DROP INDEX needs AccessExclusiveLock on a table the crawler writes all
day (the 0025 deadlock).

The downgrade rebuilds it the way 0028 builds the half one (single-process,
large maintenance_work_mem, CONCURRENTLY), which takes as long.

This revision moves `EXPECTED_SCHEMA_REVISION`: rebuild the crawler once the
online phase has finished.

Revision ID: 20261213_0029
Revises: 20261213_0028
Create Date: 2026-12-13
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20261213_0029"
down_revision: str | Sequence[str] | None = "20261213_0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ONLINE = True

_FULL = "ix_bibrec_embedding_hnsw"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_FULL}")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("SET maintenance_work_mem = '3GB'")
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_FULL} "
            "ON bibliographic_records USING hnsw (embedding vector_cosine_ops)"
        )
        op.execute("RESET max_parallel_maintenance_workers")
        op.execute("RESET maintenance_work_mem")
