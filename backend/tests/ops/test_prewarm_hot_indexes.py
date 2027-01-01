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
    TABLES_WITH_HOT_TOAST_INDEX,
    PrewarmHotIndexes,
    hot_relations,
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

    async def toast_index_of(self, table: str) -> str:
        if table in self._failing:
            msg = f'table "{table}" has no TOAST index'
            raise LookupError(msg)
        return f"toast_of_{table}"


def test_the_vector_index_is_hot() -> None:
    """The half-precision one (0028); the float index is gone (0029)."""
    assert "ix_bibrec_embedding_hnsw_half" in HOT_INDEXES
    assert "ix_bibrec_embedding_hnsw" not in HOT_INDEXES


def test_the_catalogue_heap_is_not_hot_by_default() -> None:
    """Measured on the NAS, 2026-12-18: index 2.2 GB + heap 1.2 GB + the copy
    status 1.0 GB is 4.5 GB, and shared_buffers is 4 GB. Prewarming the heap
    left the vector index 40 % resident and the KNN at 0.8-1.8 s (3-8k reads),
    worse than without it. It joins only when shared_buffers has the room."""
    assert "bibliographic_records" not in HOT_INDEXES


def test_the_heap_follows_the_indexes_when_asked() -> None:
    relations = hot_relations(include_catalogue_heap=True)

    assert relations[: len(HOT_INDEXES)] == HOT_INDEXES
    assert relations[-1] == "bibliographic_records"


def test_the_default_relations_are_the_hot_indexes() -> None:
    assert hot_relations() == HOT_INDEXES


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


def test_the_index_of_the_full_vectors_is_hot() -> None:
    """Each neighbour returned reads its full vector from TOAST; a third of those
    disk reads were of the TOAST's index, which is only 58 MB (2027-01-01)."""
    assert "bibliographic_records" in TABLES_WITH_HOT_TOAST_INDEX


async def test_a_toast_index_is_found_by_its_table() -> None:
    """Its name carries an OID, different in each database."""
    prewarmer = _Prewarmer({"a": 128, "toast_of_t": 256})

    report = await PrewarmHotIndexes(prewarmer, relations=("a",), toast_indexes_of=("t",)).execute()

    assert prewarmer.asked == ["a", "toast_of_t"]
    assert report.message == "prewarmed a (1 MB), toast_of_t (2 MB)"


async def test_a_table_without_toast_is_reported_and_doesnt_stop_the_rest() -> None:
    report = await PrewarmHotIndexes(
        _Prewarmer({"a": 128}, failing=frozenset({"t"})), relations=("a",), toast_indexes_of=("t",)
    ).execute()

    assert report.message == 'prewarmed a (1 MB); failed t: table "t" has no TOAST index'


def test_what_a_keyword_search_reads_is_hot() -> None:
    """Cold, a new word took 0.7-15 s: the relevance of each tie, the text index
    and, for a common word, the scope index (NAS, 2027-01-01)."""
    assert {
        "record_relevance_pkey",
        "ix_bibliographic_records_fts",
        "ix_bibliographic_records_scope",
    } <= set(HOT_INDEXES)
