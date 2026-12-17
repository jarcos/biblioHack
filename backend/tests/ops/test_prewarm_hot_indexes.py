"""PrewarmHotIndexes — read the indexes requests can't afford to miss into memory.

The semantic search's HNSW index is 4.8 GB against 2 GB of shared_buffers. When
a deploy's backfill pushes it out of the OS page cache, every new query reads
~20k blocks from disk (5-50 s on 2026-12-12). Reading it back right after the
migrations makes the first searches as fast as the later ones.
"""

from __future__ import annotations

import pytest

from bibliohack.ops.application.use_cases.prewarm_hot_indexes import (
    HOT_INDEXES,
    PrewarmHotIndexes,
)


class _Prewarmer:
    def __init__(self, blocks: dict[str, int], failing: frozenset[str] = frozenset()) -> None:
        self._blocks = blocks
        self._failing = failing
        self.asked: list[str] = []

    async def prewarm(self, relation: str) -> int:
        self.asked.append(relation)
        if relation in self._failing:
            msg = f'relation "{relation}" does not exist'
            raise LookupError(msg)
        return self._blocks[relation]


def test_the_vector_index_is_hot() -> None:
    """The half-precision one (0028); the float index is gone (0029)."""
    assert "ix_bibrec_embedding_hnsw_half" in HOT_INDEXES
    assert "ix_bibrec_embedding_hnsw" not in HOT_INDEXES


def test_the_catalogue_heap_is_hot() -> None:
    """The KNN filters its ~600 candidates by audience and form, a heap read
    each. EXPLAIN (ANALYZE, BUFFERS) on the NAS, 2026-12-17: cold, 4,624 reads
    and 2.95 s; hot, 92 ms. The heap was 0.6 % resident while the float
    embeddings' TOAST held 2.8 GB of shared_buffers."""
    assert "bibliographic_records" in HOT_INDEXES


def test_the_latest_copy_status_is_hot() -> None:
    """Every result page probes it per copy (2026-12-13: 491 probes at 3.3 ms
    each from disk, 1.7 s of a semantic search, the day after 0026 wrote it)."""
    assert {"copy_latest_status", "pk_copy_latest_status"} <= set(HOT_INDEXES)


async def test_every_hot_index_is_read_and_reported_in_megabytes() -> None:
    prewarmer = _Prewarmer({"a": 128, "b": 640})

    report = await PrewarmHotIndexes(prewarmer, relations=("a", "b")).execute()

    assert prewarmer.asked == ["a", "b"]
    assert report.ok
    assert report.message == "prewarmed a (1 MB), b (5 MB)"


async def test_one_failure_doesnt_stop_the_rest_and_is_reported() -> None:
    prewarmer = _Prewarmer({"b": 128}, failing=frozenset({"a"}))

    report = await PrewarmHotIndexes(prewarmer, relations=("a", "b")).execute()

    assert prewarmer.asked == ["a", "b"]
    assert not report.ok
    assert report.message == ('prewarmed b (1 MB); failed a: relation "a" does not exist')


def test_it_needs_something_to_prewarm() -> None:
    with pytest.raises(ValueError, match="relation"):
        PrewarmHotIndexes(_Prewarmer({}), relations=())


async def test_when_everything_fails_only_failures_are_reported() -> None:
    report = await PrewarmHotIndexes(
        _Prewarmer({}, failing=frozenset({"a"})), relations=("a",)
    ).execute()

    assert report.message == 'failed a: relation "a" does not exist'
