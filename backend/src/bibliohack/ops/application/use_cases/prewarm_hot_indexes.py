"""PrewarmHotIndexes — read the relations requests can't afford to miss into memory.

The semantic search walks an HNSW index (4.8 GB in float on 2026-12-12, half
that since 0028) with 2 GB of shared_buffers in front of it, so part of it
lives on the OS page cache. A deploy's
backfill can push it out of that cache too, and then every new query reads
~20k blocks from disk: 5-50 s measured right after migration 0026. The deploy
runs this after its migrations (`bibliohack ops prewarm`), so the first
searches are as fast as the later ones. `pg_prewarm.autoprewarm` covers the
other case, a Postgres restart, by restoring shared_buffers on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bibliohack.ops.application.ports import RelationPrewarmer

HOT_INDEXES: tuple[str, ...] = (
    # Half precision (0028): every KNN walks it (knn_sql.py).
    "ix_bibrec_embedding_hnsw_half",
    # Probed once per copy on every result page; written whole by 0026, so
    # cold after it (3.3 ms per probe from disk, 2026-12-13). ~1 GB together.
    "copy_latest_status",
    "pk_copy_latest_status",
)

_BLOCK_BYTES = 8192


@dataclass(frozen=True, slots=True)
class PrewarmReport:
    warmed: tuple[tuple[str, int], ...]
    failed: tuple[tuple[str, str], ...]

    @property
    def ok(self) -> bool:
        return not self.failed

    @property
    def message(self) -> str:
        parts = []
        if self.warmed:
            sizes = ", ".join(
                f"{name} ({blocks * _BLOCK_BYTES // 2**20} MB)" for name, blocks in self.warmed
            )
            parts.append(f"prewarmed {sizes}")
        if self.failed:
            parts.append("failed " + ", ".join(f"{name}: {error}" for name, error in self.failed))
        return "; ".join(parts)


class PrewarmHotIndexes:
    def __init__(
        self, prewarmer: RelationPrewarmer, *, relations: Sequence[str] = HOT_INDEXES
    ) -> None:
        if not relations:
            msg = "at least one relation to prewarm"
            raise ValueError(msg)
        self._prewarmer = prewarmer
        self._relations = tuple(relations)

    async def execute(self) -> PrewarmReport:
        warmed: list[tuple[str, int]] = []
        failed: list[tuple[str, str]] = []
        for relation in self._relations:
            try:
                warmed.append((relation, await self._prewarmer.prewarm(relation)))
            except LookupError as error:
                failed.append((relation, str(error)))
        return PrewarmReport(tuple(warmed), tuple(failed))
