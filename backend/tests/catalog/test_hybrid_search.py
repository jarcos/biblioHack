"""Unit tests for the HybridSearch use case (RRF fusion of FTS + KNN).

Fakes behind both ports — no Postgres, no HuggingFace. Covers the fusion
maths, dedup, pagination over the fused pool, the blank-query short-circuit,
and the degrade-to-keyword path when the embedder errors.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest

from bibliohack.catalog.application.dto import CatalogRecordSummary, RankedRecord
from bibliohack.catalog.application.use_cases.hybrid_search import HybridSearch, _rrf_fuse
from bibliohack.catalog.domain.literary_profile import SearchScope

if TYPE_CHECKING:
    from collections.abc import Sequence

pytestmark = pytest.mark.asyncio


def _summary(titn: int, *, relevance_score: float = 0.0) -> CatalogRecordSummary:
    return CatalogRecordSummary(
        titn=titn,
        title=f"Libro {titn}",
        authors=(),
        publisher=None,
        pub_year=None,
        copies_count=1,
        relevance_score=relevance_score,
    )


def _ranked(titn: int, *, relevance_score: float = 0.0) -> RankedRecord:
    return RankedRecord(record_id=UUID(int=titn), titn=titn, relevance_score=relevance_score)


async def test_rrf_breaks_equal_fusion_ties_by_relevance() -> None:
    """D16: when two records earn the same RRF score at the same best rank,
    the higher catalogue relevance_score wins (it only breaks the tie)."""
    low = _ranked(10, relevance_score=0.2)
    high = _ranked(20, relevance_score=0.8)
    # Each appears once, at rank 1 of its own list → identical RRF score and
    # best_rank, so only relevance can order them.
    fused = _rrf_fuse((low,), (high,))
    assert [s.titn for s in fused] == [20, 10]


class _FakeEmbedder:
    def __init__(self, vector: list[float] | None = None, *, boom: bool = False) -> None:
        self._vector = vector if vector is not None else [0.1]
        self._boom = boom
        self.embedded: list[str] = []

    @property
    def dimensions(self) -> int:
        return len(self._vector)

    def embed_documents(self, texts: object) -> list[list[float]]:  # pragma: no cover
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        if self._boom:
            msg = "HF is having a moment"
            raise RuntimeError(msg)
        self.embedded.append(text)
        return self._vector


class _FakeReadRepo:
    """Returns canned ranked lists; records the calls it receives."""

    def __init__(
        self,
        keyword_titns: list[int],
        semantic_titns: list[int],
    ) -> None:
        self._keyword = keyword_titns
        self._semantic = semantic_titns
        self.search_calls: list[dict[str, object]] = []
        self.semantic_calls: list[dict[str, object]] = []
        self.summarised: list[list[object]] = []
        self.gone: set[int] = set()

    async def keyword_ranking(
        self,
        *,
        query: str,
        limit: int,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> tuple[RankedRecord, ...]:
        self.search_calls.append(
            {
                "query": query,
                "limit": limit,
                "scope": scope,
                "library_branch_codes": library_branch_codes,
            }
        )
        return tuple(_ranked(t) for t in self._keyword)

    async def semantic_ranking(
        self,
        *,
        query_vector: object,
        limit: int,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> tuple[RankedRecord, ...]:
        self.semantic_calls.append(
            {
                "query_vector": query_vector,
                "limit": limit,
                "scope": scope,
                "library_branch_codes": library_branch_codes,
            }
        )
        return tuple(_ranked(t) for t in self._semantic)

    async def summaries_by_record_ids(
        self, record_ids: Sequence[object]
    ) -> dict[object, CatalogRecordSummary]:
        self.summarised.append(list(record_ids))
        return {
            rid: _summary(rid.int)
            for rid in record_ids
            if isinstance(rid, UUID) and rid.int not in self.gone
        }


async def test_record_ranked_by_both_lists_wins() -> None:
    # 7 is mid-list in both rankings; 1 and 9 each lead only one list.
    # RRF: score(7) = 1/62 + 1/62 > score(1) = 1/61 > ... so 7 must fuse first.
    repo = _FakeReadRepo(keyword_titns=[1, 7, 3], semantic_titns=[9, 7, 5])
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(query="guerra")

    titns = [item.titn for item in page.items]
    assert titns[0] == 7
    # Both single-list leaders follow, keyword's first (equal score, rank tie → titn).
    assert set(titns) == {1, 3, 5, 7, 9}
    assert page.total == 5
    assert titns[1:3] == [1, 9]


async def test_duplicates_are_fused_not_repeated() -> None:
    repo = _FakeReadRepo(keyword_titns=[1, 2], semantic_titns=[2, 1])
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(query="x")

    titns = [item.titn for item in page.items]
    assert sorted(titns) == [1, 2]
    assert page.total == 2


async def test_pagination_slices_the_fused_pool() -> None:
    repo = _FakeReadRepo(keyword_titns=[1, 2, 3, 4], semantic_titns=[])
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(
        query="x", limit=2, offset=2
    )

    assert [item.titn for item in page.items] == [3, 4]
    assert page.total == 4
    assert page.has_more is False


async def test_embedder_failure_degrades_to_keyword_ranking() -> None:
    repo = _FakeReadRepo(keyword_titns=[1, 2, 3], semantic_titns=[9])
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder(boom=True)).execute(query="x")

    # Semantic never ran; the keyword ranking survives untouched.
    assert repo.semantic_calls == []
    assert [item.titn for item in page.items] == [1, 2, 3]


async def test_blank_query_short_circuits() -> None:
    embedder = _FakeEmbedder()
    repo = _FakeReadRepo(keyword_titns=[1], semantic_titns=[1])
    page = await HybridSearch(read_repo=repo, embedder=embedder).execute(query="   ")

    assert page.items == ()
    assert page.total == 0
    assert embedder.embedded == []
    assert repo.search_calls == []


async def test_scope_threads_through_to_both_rankers() -> None:
    repo = _FakeReadRepo(keyword_titns=[1], semantic_titns=[2])
    await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(
        query="x", scope=SearchScope.ALL
    )

    assert repo.search_calls[0]["scope"] is SearchScope.ALL
    assert repo.semantic_calls[0]["scope"] is SearchScope.ALL


async def test_library_scope_threads_through_to_both_rankers() -> None:
    repo = _FakeReadRepo(keyword_titns=[1], semantic_titns=[2])
    await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(
        query="x", library_branch_codes=["AL03", "AL04"]
    )

    assert repo.search_calls[0]["library_branch_codes"] == ["AL03", "AL04"]
    assert repo.semantic_calls[0]["library_branch_codes"] == ["AL03", "AL04"]


async def test_only_the_records_of_the_page_are_prepared() -> None:
    """Authors, copies and covers of up to 100 candidates were read to show 20:
    some 2.4 s from disk per 50 records (NAS, 2027-01-01)."""
    repo = _FakeReadRepo(keyword_titns=[1, 2, 3, 4], semantic_titns=[5, 6])
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(
        query="x", limit=2, offset=1
    )

    assert repo.summarised == [[UUID(int=i.titn) for i in page.items]]
    assert len(page.items) == 2
    assert page.total == 6


async def test_a_record_deleted_meanwhile_is_left_out() -> None:
    repo = _FakeReadRepo(keyword_titns=[1, 2], semantic_titns=[])
    repo.gone = {1}
    page = await HybridSearch(read_repo=repo, embedder=_FakeEmbedder()).execute(query="x")

    assert [item.titn for item in page.items] == [2]
