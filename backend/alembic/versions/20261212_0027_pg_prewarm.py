"""pg_prewarm, to read the vector index back into memory after a deploy.

Revision ID: 20261212_0027
Revises: 20261212_0026
Create Date: 2026-12-12

The HNSW index (4.8 GB) outgrows shared_buffers, and a deploy's backfill can
push it out of the OS page cache: new semantic searches then read ~20k blocks
from disk each (5-50 s). `bibliohack ops prewarm` reads it back with
`pg_prewarm`; `pg_prewarm.autoprewarm` (docker-compose.prod.yml) restores
shared_buffers after a restart, which needs only the preloaded library, not
this extension.
"""

from __future__ import annotations

from alembic import op

revision = "20261212_0027"
down_revision = "20261212_0026"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_prewarm")


def downgrade() -> None:
    op.execute("DROP EXTENSION IF EXISTS pg_prewarm")
