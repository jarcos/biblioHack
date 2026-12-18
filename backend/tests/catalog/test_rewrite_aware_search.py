"""RewriteAwareSearch unit tests — in-memory fakes, no DB, no network.

Pins the orchestration contract: the heuristic gate, structured→browse
routing, the zero-result fallback, and the cleaned-query free-text path.
"""

from __future__ import annotations

import asyncio
import threading

import pytest

from bibliohack.catalog.application.dto import (
    BrowsePage,
    CatalogRecordSummary,
    RewrittenQuery,
    SearchPage,
)
from bibliohack.catalog.application.use_cases.rewrite_aware_search import (
    RewriteAwareSearch,
    asks_for_structure,
    should_rewrite,
)


def _summary(titn: int, title: str) -> CatalogRecordSummary:
    return CatalogRecordSummary(
        titn=titn, title=title, authors=(), publisher=None, pub_year=None, copies_count=0
    )


class _FakeRepo:
    """Records the last browse/search call and returns canned pages."""

    def __init__(self, *, browse_items: tuple[CatalogRecordSummary, ...]) -> None:
        self._browse_items = browse_items
        self.browse_kwargs: dict[str, object] | None = None
        self.search_kwargs: dict[str, object] | None = None

    async def browse(self, **kwargs: object) -> BrowsePage:
        self.browse_kwargs = kwargs
        return BrowsePage(
            items=self._browse_items,
            total=len(self._browse_items),
            limit=int(kwargs.get("limit", 20)),  # type: ignore[arg-type]
            offset=int(kwargs.get("offset", 0)),  # type: ignore[arg-type]
            facets={},
        )

    async def search(self, **kwargs: object) -> SearchPage:
        self.search_kwargs = kwargs
        return SearchPage(
            query=str(kwargs.get("query", "")),
            items=(_summary(99, "literal hit"),),
            total=1,
            limit=int(kwargs.get("limit", 20)),  # type: ignore[arg-type]
            offset=int(kwargs.get("offset", 0)),  # type: ignore[arg-type]
        )


class _FakeRewriter:
    def __init__(self, result: RewrittenQuery | None) -> None:
        self._result = result
        self.calls = 0

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        self.calls += 1
        return self._result


# ── should_rewrite heuristic ───────────────────────────────────


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Sapiens", False),
        ("García Márquez", False),
        ("la sombra del viento", True),  # 4 words
        ("lo último de Sapiens", True),  # NL cue
        ("¿qué leer este verano?", True),  # question
        ("libros de Cela", True),  # NL cue, short
    ],
)
def test_should_rewrite_heuristic(query: str, expected: bool) -> None:
    assert should_rewrite(query) is expected


# ── orchestration ──────────────────────────────────────────────


async def test_structured_rewrite_routes_to_browse() -> None:
    repo = _FakeRepo(browse_items=(_summary(1, "Sapiens"),))
    rewriter = _FakeRewriter(RewrittenQuery(author="Yuval Noah Harari", sort="newest"))

    page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="lo último de Sapiens")

    assert applied is not None
    assert applied.author == "Yuval Noah Harari"
    assert [i.titn for i in page.items] == [1]
    assert repo.browse_kwargs is not None
    assert repo.browse_kwargs["author"] == "Yuval Noah Harari"
    assert repo.browse_kwargs["sort"] == "newest"
    assert repo.search_kwargs is None  # never touched the free-text path


async def test_zero_result_browse_falls_back_to_literal() -> None:
    repo = _FakeRepo(browse_items=())  # browse finds nothing
    rewriter = _FakeRewriter(RewrittenQuery(author="Nadie Existente"))

    page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="lo último de Nadie Existente")

    assert applied is None  # rewrite was abandoned
    assert repo.search_kwargs is not None  # literal search ran
    assert page.items[0].titn == 99


async def test_short_query_skips_the_llm() -> None:
    repo = _FakeRepo(browse_items=(_summary(1, "x"),))
    rewriter = _FakeRewriter(RewrittenQuery(author="Should Not Be Used"))

    _page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="Sapiens")

    assert rewriter.calls == 0  # heuristic gated it out
    assert applied is None
    assert repo.search_kwargs is not None
    assert repo.search_kwargs["query"] == "Sapiens"


async def test_rewriter_returns_none_runs_literal() -> None:
    repo = _FakeRepo(browse_items=())
    rewriter = _FakeRewriter(None)

    _page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="algo que no se puede interpretar")

    assert rewriter.calls == 1
    assert applied is None
    assert repo.search_kwargs is not None


async def test_cleaned_query_only_applied_silently() -> None:
    repo = _FakeRepo(browse_items=())
    rewriter = _FakeRewriter(RewrittenQuery(cleaned_query="misterio Sevilla"))

    _page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="novelas de misterio ambientadas en Sevilla")

    assert applied is None  # nothing structured → no chip
    assert repo.search_kwargs is not None
    assert repo.search_kwargs["query"] == "misterio Sevilla"  # cleaned text used


# ── semantic mode: only queries with structure pay the LLM (2026-12-13) ──
#
# A new semantic search runs rewrite + embedding + KNN in a row, and the two
# OpenRouter calls alone sum to ~2 s. A descriptive query gains little from the
# rewrite (the embedding reads it as it is), so in semantic mode only a query
# that asks for an author, a date, an order or "something like X" is rewritten.


@pytest.mark.parametrize(
    "query",
    [
        "lo último de Javier Cercas",  # order cue
        "novelas de Carmen Martín Gaite",  # a name past the first word
        "libros de Cela",
        "libros publicados después de 2010",  # a year
        "novelas de misterio de los años noventa",  # a decade
        "ensayos recientes sobre el clima",  # order cue
        "algo parecido a el nombre de la rosa",  # similarity
        "obras del autor de patria",  # author cue
    ],
)
def test_a_query_with_structure_asks_for_it(query: str) -> None:
    assert asks_for_structure(query) is True


@pytest.mark.parametrize(
    "query",
    [
        "novelas sobre el mar y los faros",
        "memorias de un médico rural en la posguerra",
        "cómics de superhéroes para principiantes",
        "libros de cocina mediterránea saludable",
        "Historia del flamenco y sus cantaores",  # capital only at the start
    ],
)
def test_a_descriptive_query_does_not(query: str) -> None:
    assert asks_for_structure(query) is False


async def test_semantic_mode_sends_a_descriptive_query_straight_to_search() -> None:
    repo = _FakeRepo(browse_items=())
    rewriter = _FakeRewriter(RewrittenQuery(cleaned_query="mar faros"))

    await RewriteAwareSearch(read_repo=repo, embedder=None, rewriter=rewriter).execute(
        query="novelas sobre el mar y los faros", mode="semantic"
    )

    assert rewriter.calls == 0
    assert repo.search_kwargs is not None
    assert repo.search_kwargs["query"] == "novelas sobre el mar y los faros"


async def test_semantic_mode_still_rewrites_a_query_with_structure() -> None:
    repo = _FakeRepo(browse_items=(_summary(1, "El impostor"),))
    rewriter = _FakeRewriter(RewrittenQuery(author="Javier Cercas", sort="newest"))

    _page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=None, rewriter=rewriter
    ).execute(query="lo último de Javier Cercas", mode="semantic")

    assert rewriter.calls == 1
    assert applied is not None
    assert repo.browse_kwargs is not None


async def test_keyword_mode_keeps_rewriting_descriptive_queries() -> None:
    repo = _FakeRepo(browse_items=())
    rewriter = _FakeRewriter(RewrittenQuery(cleaned_query="mar faros"))

    await RewriteAwareSearch(read_repo=repo, embedder=None, rewriter=rewriter).execute(
        query="novelas sobre el mar y los faros", mode="keyword"
    )

    assert rewriter.calls == 1


# ── semantic mode: the original query is embedded while the LLM rewrites ──
#
# Launch blocker md-1. Rewrite (~1 s) and embedding (~0.4 s) used to run in a
# row. The embedding of the literal query now starts with the rewrite, so a
# rewrite that is slow, fails or only tidies the query costs nothing extra.


class _SemanticRepo(_FakeRepo):
    def __init__(self) -> None:
        super().__init__(browse_items=())
        self.semantic_kwargs: dict[str, object] | None = None

    async def semantic_search(self, **kwargs: object) -> SearchPage:
        self.semantic_kwargs = kwargs
        return SearchPage(query=str(kwargs.get("query", "")), items=(), total=0, limit=20, offset=0)


class _RecordingEmbedder:
    dimensions = 3

    def __init__(self, *, fail: bool = False) -> None:
        self.texts: list[str] = []
        self.started = threading.Event()
        self._fail = fail

    def embed_documents(self, texts: object) -> list[list[float]]:
        raise NotImplementedError

    def embed_query(self, text: str) -> list[float]:
        self.texts.append(text)
        self.started.set()
        if self._fail:
            msg = "provider down"
            raise RuntimeError(msg)
        return [1.0, 0.0, 0.0] if "cleaned" not in text else [0.0, 1.0, 0.0]


class _GatedRewriter:
    """Answers only once the embedder has started — proves they overlap."""

    def __init__(self, embedder: _RecordingEmbedder, result: RewrittenQuery | None) -> None:
        self._embedder = embedder
        self._result = result
        self.embedding_had_started = False

    async def rewrite(self, query: str) -> RewrittenQuery | None:
        for _ in range(100):
            if self._embedder.started.is_set():
                self.embedding_had_started = True
                break
            await asyncio.sleep(0.01)
        return self._result


async def test_semantic_mode_embeds_the_original_query_while_the_rewrite_runs() -> None:
    repo, embedder = _SemanticRepo(), _RecordingEmbedder()
    rewriter = _GatedRewriter(embedder, None)  # rewrite timed out

    await RewriteAwareSearch(read_repo=repo, embedder=embedder, rewriter=rewriter).execute(
        query="lo último de Javier Cercas sobre la guerra", mode="semantic"
    )

    assert rewriter.embedding_had_started is True
    assert embedder.texts == ["lo último de Javier Cercas sobre la guerra"]  # one call, reused
    assert repo.semantic_kwargs is not None
    assert repo.semantic_kwargs["query_vector"] == [1.0, 0.0, 0.0]


async def test_semantic_mode_embeds_the_cleaned_query_when_the_rewrite_tidies_it() -> None:
    repo, embedder = _SemanticRepo(), _RecordingEmbedder()
    rewriter = _GatedRewriter(embedder, RewrittenQuery(cleaned_query="cleaned guerra civil"))

    await RewriteAwareSearch(read_repo=repo, embedder=embedder, rewriter=rewriter).execute(
        query="lo último sobre la guerra civil", mode="semantic"
    )

    assert repo.semantic_kwargs is not None
    assert repo.semantic_kwargs["query_vector"] == [0.0, 1.0, 0.0]
    assert "cleaned guerra civil" in embedder.texts


async def test_semantic_mode_still_degrades_when_the_early_embedding_fails() -> None:
    repo, embedder = _SemanticRepo(), _RecordingEmbedder(fail=True)
    rewriter = _GatedRewriter(embedder, None)

    page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=embedder, rewriter=rewriter
    ).execute(query="lo último de Javier Cercas sobre la guerra", mode="semantic")

    assert applied is None
    assert repo.semantic_kwargs is None  # fell back to keyword
    assert repo.search_kwargs is not None
    assert page.total == 1
    # The provider already failed once: asking it again would double the wait
    # (md-1: 6 s observed with a 3 s deadline each).
    assert len(embedder.texts) == 1


async def test_a_structured_rewrite_does_not_wait_for_the_early_embedding() -> None:
    repo, embedder = _SemanticRepo(), _RecordingEmbedder()
    rewriter = _GatedRewriter(embedder, RewrittenQuery(author="Javier Cercas", sort="newest"))
    repo._browse_items = (_summary(1, "El impostor"),)

    _page, applied = await RewriteAwareSearch(
        read_repo=repo, embedder=embedder, rewriter=rewriter
    ).execute(query="lo último de Javier Cercas", mode="semantic")

    assert applied is not None
    assert repo.semantic_kwargs is None
