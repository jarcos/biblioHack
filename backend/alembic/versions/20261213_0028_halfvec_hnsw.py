"""A half-precision HNSW index for the KNN queries (phase 1: build it).

On 2026-12-13 a new semantic search touched ~23k pages of the float index:
4.8 GB with 38% of the catalogue embedded (it heads for ~12 GB), against 2 GB
of shared_buffers. A 1024-float vector fills a 8 KB page on its own. Half
precision (`halfvec`, 2 bytes per dimension) halves the index. BGE-M3 vectors
are L2-normalised, so the rounding moves cosine distances by ~1e-3, below what
separates useful neighbours.

**An expression index, not a column change.** `ALTER COLUMN ... TYPE halfvec`
rewrites the 1.7M-row table under AccessExclusiveLock, with the embedding
backfill writing it all day. `(embedding::halfvec(1024))` leaves the column
alone. Queries must order by that same expression to use the index.

**Two phases.** This revision only builds the index, CONCURRENTLY, in the
detached online phase (`ONLINE`). That takes a long while on the NAS. The
queries keep the float index meanwhile: switching them now would leave them
with no index until the build ends. The next revision moves the queries and
drops the float index.

The build runs single-process with a large `maintenance_work_mem`: a parallel
HNSW build puts its graph in shared memory, which `shm_size: 2gb` caps (the
restore drill of 2026-08-28 lost the float index to exactly that). A build
that died half-way leaves an INVALID index. It is dropped and rebuilt, unless
another session is still building it: then this waits for it, as in 0025.

This revision moves `EXPECTED_SCHEMA_REVISION`. During the build the database
stays on 0027, which the running crawler expects. Rebuild the crawler once the
online phase has finished (`docker logs -f bibliohack-migrate-online`).

Revision ID: 20261213_0028
Revises: 20261212_0027
Create Date: 2026-12-13
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20261213_0028"
down_revision: str | Sequence[str] | None = "20261212_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# An index build only (CONCURRENTLY, never blocking the API): the deploy leaves
# this revision to the detached online phase (`bibliohack ops migrate`).
ONLINE = True

_HALF = "ix_bibrec_embedding_hnsw_half"
_DEFINITION = "USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops)"

# The graph of ~650k half vectors is ~1.6 GB; room to grow with the backfill.
_BUILD_MEMORY = "3GB"

_POLL_SECONDS = 2.0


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
        while _being_built(_HALF):
            time.sleep(_POLL_SECONDS)
        if _validity(_HALF) is False:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_HALF}")
        op.execute(f"SET maintenance_work_mem = '{_BUILD_MEMORY}'")
        op.execute("SET max_parallel_maintenance_workers = 0")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_HALF} ON bibliographic_records {_DEFINITION}"
        )
        op.execute("RESET max_parallel_maintenance_workers")
        op.execute("RESET maintenance_work_mem")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_HALF}")
