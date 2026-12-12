"""Each copy's latest observed status, as a read model (`copy_latest_status`).

«Solo disponibles» asks, for every copy, what its LATEST snapshot says.
Derived from `availability_snapshots` on the fly (11.8M rows, 1.6 GB) the
catalogue-wide count ran ~5 min on prod. This table holds one row per observed
copy, so the question becomes a join on a primary key, and the copies whose
latest status blocks a loan (~170k of 10.8M on 2026-12-12) sit in a partial
index.

- Kept current by an AFTER INSERT trigger on the hypertable, not by app code:
  whoever writes a snapshot (the crawler image may predate this revision, and
  the ingest path writes snapshots too) updates it. A newer `observed_at`
  wins; a late-arriving older observation is ignored. Rows skipped by
  `ON CONFLICT DO NOTHING` don't fire the trigger.
- No foreign key to `copies`: adding one would lock `copies` for the rest of
  the transaction, and an ingest transaction writes copies *then* snapshots,
  which is the lock order that deadlocked 0025. Copies are never deleted (the
  ingest marks them inactive), so nothing is left dangling in practice, and
  readers always join from `copies`.
- Backfill: one DISTINCT ON over the hypertable with a raised `work_mem`
  (~40 s on prod instead of > 3 min spilling to disk), then the primary key
  (~30 s). Both before the trigger, while the crawler keeps writing.
- Catch-up: creating the trigger waits for in-flight snapshot writers; once it
  is in place, the last day of snapshots is re-applied, so a row committed
  between the backfill's read and the trigger is not lost.

Blocking-phase revision (it writes data): it runs in the deploy job, about a
minute and a half on prod.

Revision ID: 20261212_0026
Revises: 20261212_0025
Create Date: 2026-12-12
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "20261212_0026"
down_revision: str | Sequence[str] | None = "20261212_0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Mirrors the catalogue's _BLOCKING_STATUSES: the statuses that keep a copy off
# the shelf. If that set ever changes, the partial index only stops helping.
_BLOCKING = "('loaned', 'reserved', 'unavailable')"

_NEWEST_PER_COPY = """
    SELECT DISTINCT ON (copy_id) copy_id, status, observed_at
    FROM availability_snapshots
    {where}
    ORDER BY copy_id, observed_at DESC
"""

_NEWER_WINS = """
    ON CONFLICT (copy_id) DO UPDATE
    SET status = EXCLUDED.status, observed_at = EXCLUDED.observed_at
    WHERE copy_latest_status.observed_at < EXCLUDED.observed_at
"""


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE copy_latest_status (
            copy_id UUID NOT NULL,
            status VARCHAR(16) NOT NULL,
            observed_at TIMESTAMPTZ NOT NULL
        )
        """
    )
    op.execute("SET LOCAL work_mem = '256MB'")
    op.execute(
        "INSERT INTO copy_latest_status (copy_id, status, observed_at)"
        + _NEWEST_PER_COPY.format(where="")
    )
    op.execute(
        "ALTER TABLE copy_latest_status ADD CONSTRAINT pk_copy_latest_status PRIMARY KEY (copy_id)"
    )
    op.execute(
        "CREATE INDEX ix_copy_latest_status_blocked ON copy_latest_status (copy_id) "
        f"WHERE status IN {_BLOCKING}"
    )
    op.execute(
        f"""
        CREATE FUNCTION copy_latest_status_track() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO copy_latest_status (copy_id, status, observed_at)
            VALUES (NEW.copy_id, NEW.status, NEW.observed_at)
            {_NEWER_WINS};
            RETURN NULL;
        END;
        $$
        """  # noqa: S608 (module constants, no user input)
    )
    op.execute(
        """
        CREATE TRIGGER trg_copy_latest_status_track
        AFTER INSERT ON availability_snapshots
        FOR EACH ROW EXECUTE FUNCTION copy_latest_status_track()
        """
    )
    op.execute(
        "INSERT INTO copy_latest_status (copy_id, status, observed_at)"
        + _NEWEST_PER_COPY.format(where="WHERE observed_at >= now() - interval '1 day'")
        + _NEWER_WINS
    )
    op.execute("RESET work_mem")
    # Fresh statistics now, not when autovacuum gets round to 10.8M new rows:
    # without them the first cube plans blind (366 s for one branch on prod).
    op.execute("ANALYZE copy_latest_status")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'metrics') THEN
                GRANT SELECT ON copy_latest_status TO metrics;
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_copy_latest_status_track ON availability_snapshots")
    op.execute("DROP FUNCTION IF EXISTS copy_latest_status_track()")
    op.execute("DROP TABLE IF EXISTS copy_latest_status")
