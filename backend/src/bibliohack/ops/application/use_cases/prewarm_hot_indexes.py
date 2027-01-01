"""PrewarmHotIndexes — read the relations requests can't afford to miss into memory.

The semantic search walks an HNSW index (1.6 GB in half precision since
0028/0029) and every result page probes `copy_latest_status`. Left to the OS
page cache, they get pushed out by anything big on the NAS (a backfill, an SMB
copy), and then every new query reads thousands of blocks from the HDDs: 5-50 s
measured on 2026-12-12 and 13. The deploy runs this after its migrations
(`bibliohack ops prewarm`) to load them into shared_buffers (4 GB), where they
stay. `pg_prewarm.autoprewarm` covers a Postgres restart on its own.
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
    # A search reads the relevance of every record tied in rank, from this
    # index alone (0030); a common word also reads the scope index. Cold, a new
    # word took 0.7-15 s (NAS, 2027-01-01). Some 290 MB the three.
    "record_relevance_pkey",
    "ix_bibliographic_records_fts",
    "ix_bibliographic_records_scope",
)

# Every neighbour a KNN returns reads its full vector from TOAST, through the
# TOAST's index. The vectors (4.7 GB) don't fit in memory; their index is 58 MB
# and was a third of the disk reads (NAS, 2027-01-01).
TABLES_WITH_HOT_TOAST_INDEX: tuple[str, ...] = ("bibliographic_records",)

# The KNN reads one heap tuple per candidate to apply the scope filter
# (audience, literary_form): 1.2 GB without the TOAST. Cold, 4,624 reads and
# 2.95 s; hot, 92 ms (EXPLAIN on the NAS, 2026-12-17). But the hot set is then
# 4.5 GB against 4 GB of shared_buffers, and the vector index is the one that
# loses (40 % resident, KNN 0.8-1.8 s, 2026-12-18). Opt in once there is room.
CATALOGUE_HEAP = "bibliographic_records"


def hot_relations(*, include_catalogue_heap: bool = False) -> tuple[str, ...]:
    return (*HOT_INDEXES, CATALOGUE_HEAP) if include_catalogue_heap else HOT_INDEXES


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
        self,
        prewarmer: RelationPrewarmer,
        *,
        relations: Sequence[str] = HOT_INDEXES,
        toast_indexes_of: Sequence[str] = (),
    ) -> None:
        if not relations:
            msg = "at least one relation to prewarm"
            raise ValueError(msg)
        self._prewarmer = prewarmer
        self._relations = tuple(relations)
        self._toast_indexes_of = tuple(toast_indexes_of)

    async def execute(self) -> PrewarmReport:
        warmed: list[tuple[str, int]] = []
        failed: list[tuple[str, str]] = []
        for relation in self._relations:
            try:
                warmed.append((relation, await self._prewarmer.prewarm(relation)))
            except LookupError as error:
                failed.append((relation, str(error)))
        for table in self._toast_indexes_of:
            try:
                index = await self._prewarmer.toast_index_of(table)
                warmed.append((index, await self._prewarmer.prewarm(index)))
            except LookupError as error:
                failed.append((table, str(error)))
        return PrewarmReport(tuple(warmed), tuple(failed))
