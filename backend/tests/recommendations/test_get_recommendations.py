"""GetRecommendations use-case tests (in-memory fakes)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from bibliohack.recommendations.application.ports import (
    CachedBatch,
    Candidate,
    CandidateBatch,
    ColdStartProfile,
    WeightedSignals,
)
from bibliohack.recommendations.application.use_cases.get_recommendations import (
    GetRecommendations,
    RecommendationsError,
)
from bibliohack.recommendations.domain.recommendation import Recommendation
from bibliohack.shared.application.result import Err, Ok

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bibliohack.recommendations.domain.feedback import FeedbackSignal


class FakeShelf:
    def __init__(self, fingerprint: str | None, *, raw_shelf: tuple[str, ...] = ()) -> None:
        self._fingerprint = fingerprint
        self._raw_shelf = raw_shelf

    async def fingerprint(self, user_id: str) -> str | None:
        return self._fingerprint

    async def raw_shelf(self, user_id: str) -> tuple[str, ...]:
        return self._raw_shelf


class FakeRetriever:
    def __init__(
        self, batch: CandidateBatch, *, cold_start_batch: CandidateBatch | None = None
    ) -> None:
        self._batch = batch
        self._cold_start_batch = cold_start_batch or CandidateBatch(liked_books=(), candidates=())
        self.calls = 0
        self.cold_start_calls = 0
        self.last_kwargs: dict[str, object] = {}

    async def retrieve(
        self,
        user_id: str,
        *,
        limit: int,
        followed_branch_codes: list[str] | None = None,
        nearby_only: bool = False,
        feedback: WeightedSignals | None = None,
    ) -> CandidateBatch:
        self.calls += 1
        self.last_kwargs = {
            "limit": limit,
            "followed_branch_codes": followed_branch_codes,
            "nearby_only": nearby_only,
            "feedback": feedback,
        }
        return self._batch

    async def retrieve_cold_start(
        self,
        user_id: str,
        descriptor: str,
        *,
        limit: int,
        feedback: WeightedSignals | None = None,
    ) -> CandidateBatch:
        self.cold_start_calls += 1
        self.last_kwargs = {"feedback": feedback}
        return self._cold_start_batch


class FakeClassifier:
    def __init__(self, profile: ColdStartProfile | None = None) -> None:
        self._profile = profile
        self.calls = 0

    async def infer(self, shelf_titles: Sequence[str]) -> ColdStartProfile | None:
        self.calls += 1
        return self._profile


class FakeReadWorks:
    def __init__(self, *record_ids: str) -> None:
        self._read = frozenset(record_ids)

    async def already_read(self, candidates: Sequence[Candidate]) -> frozenset[str]:
        return self._read


class FakeRationales:
    def __init__(self, rationales: dict[str, str] | None = None) -> None:
        self._rationales = rationales or {}

    async def write(
        self, *, liked_books: Sequence[str], candidates: Sequence[Candidate]
    ) -> dict[str, str]:
        return self._rationales


class FakeFeedback:
    """In-memory FeedbackStore: a fixed state hash + weighted signals.

    Default is "no feedback" (empty hash, empty signals) so existing tests keep
    the pre-P1 cache key and centroid behaviour.
    """

    def __init__(self, *, state_hash: str = "", signals: WeightedSignals | None = None) -> None:
        self._state_hash = state_hash
        self._signals = signals or WeightedSignals()
        self.recorded: list[tuple[str, str, FeedbackSignal]] = []

    async def record(
        self, user_id: str, record_id: str, signal: FeedbackSignal, *, rating: int | None = None
    ) -> None:
        self.recorded.append((user_id, record_id, signal))

    async def state_hash(self, user_id: str) -> str:
        return self._state_hash

    async def weighted_signals(self, user_id: str) -> WeightedSignals:
        return self._signals


class FakeRepository:
    def __init__(
        self,
        cached: tuple[Recommendation, ...] | None = None,
        *,
        cached_tastes: tuple[str, ...] = (),
    ) -> None:
        self._cached = cached
        self._cached_tastes = cached_tastes
        self.replaced: tuple[str, tuple[Recommendation, ...]] | None = None
        self.replaced_tastes: tuple[str, ...] | None = None

    async def get_cached(self, user_id: str, cache_key: str) -> CachedBatch | None:
        if self._cached is None:
            return None
        return CachedBatch(recommendations=self._cached, inferred_tastes=self._cached_tastes)

    async def replace(
        self,
        user_id: str,
        cache_key: str,
        recommendations: Sequence[Recommendation],
        *,
        inferred_tastes: Sequence[str] = (),
    ) -> None:
        self.replaced = (cache_key, tuple(recommendations))
        self.replaced_tastes = tuple(inferred_tastes)


def _batch() -> CandidateBatch:
    return CandidateBatch(
        liked_books=("Cien años de soledad — García Márquez",),
        candidates=(
            Candidate(record_id="rec-1", title="Nada", author="Carmen Laforet", score=0.91),
            Candidate(record_id="rec-2", title="La colmena", author="Cela", score=0.88),
        ),
    )


async def test_empty_profile_short_circuits() -> None:
    """No matched books AND an empty raw shelf → EMPTY_PROFILE, nothing retrieved."""
    retriever = FakeRetriever(_batch())
    classifier = FakeClassifier(ColdStartProfile(descriptor="x"))
    result = await GetRecommendations(
        shelf=FakeShelf(None),  # empty raw_shelf by default
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(),
        classifier=classifier,
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")
    assert result == Err(RecommendationsError.EMPTY_PROFILE)
    assert retriever.calls == 0
    assert classifier.calls == 0  # empty shelf short-circuits before the LLM


async def test_cache_hit_skips_retrieval() -> None:
    cached = (Recommendation(record_id="rec-9", score=0.8, rationale="ya generada"),)
    retriever = FakeRetriever(_batch())
    result = await GetRecommendations(
        shelf=FakeShelf("fp-1"),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(cached=cached),
        classifier=FakeClassifier(),
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")
    assert isinstance(result, Ok)
    assert result.value.recommendations == cached
    assert result.value.cold_start is False
    assert retriever.calls == 0


async def test_cache_miss_generates_decorates_and_persists() -> None:
    repository = FakeRepository()
    result = await GetRecommendations(
        shelf=FakeShelf("fp-1"),
        retriever=FakeRetriever(_batch()),
        read_works=FakeReadWorks(),
        rationales=FakeRationales({"rec-1": "Posguerra íntima, como lo que sueles puntuar alto."}),
        repository=repository,
        classifier=FakeClassifier(),
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")

    assert isinstance(result, Ok)
    first, second = result.value.recommendations
    assert first.rationale == "Posguerra íntima, como lo que sueles puntuar alto."
    assert second.rationale is None  # the LLM only covered rec-1
    assert repository.replaced is not None
    assert repository.replaced[0] == "fp-1"
    assert repository.replaced[1] == result.value.recommendations


async def test_empty_retrieval_is_cached_ok() -> None:
    repository = FakeRepository()
    result = await GetRecommendations(
        shelf=FakeShelf("fp-1"),
        retriever=FakeRetriever(CandidateBatch(liked_books=(), candidates=())),
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=repository,
        classifier=FakeClassifier(),
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")
    assert isinstance(result, Ok)
    assert result.value.recommendations == ()
    assert repository.replaced == ("fp-1", ())


async def test_library_context_threads_to_retriever() -> None:
    retriever = FakeRetriever(_batch())
    await GetRecommendations(
        shelf=FakeShelf("fp-1"),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(),
        classifier=FakeClassifier(),
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1", library_codes=["AL03", "AL04"], nearby_only=True)
    assert retriever.last_kwargs["followed_branch_codes"] == ["AL03", "AL04"]
    assert retriever.last_kwargs["nearby_only"] is True


async def test_library_context_changes_the_cache_key() -> None:
    """No follows → plain fingerprint; follows / nearby → distinct keys."""

    async def key_for(library_codes: list[str] | None, *, nearby: bool) -> str:
        repo = FakeRepository()
        await GetRecommendations(
            shelf=FakeShelf("fp-1"),
            retriever=FakeRetriever(_batch()),
            read_works=FakeReadWorks(),
            rationales=FakeRationales(),
            repository=repo,
            classifier=FakeClassifier(),
            feedback=FakeFeedback(),
            limit=10,
        ).execute("u-1", library_codes=library_codes, nearby_only=nearby)
        assert repo.replaced is not None
        return repo.replaced[0]

    plain = await key_for(None, nearby=False)
    mine = await key_for(["AL03"], nearby=False)
    nearby_only = await key_for(["AL03"], nearby=True)

    assert plain == "fp-1"  # no library context → unchanged (back-compat)
    assert mine != plain
    assert nearby_only != mine  # toggling nearby regenerates


# ── feedback (chat-recs P1, §D4) ────────────────────────────────


async def test_feedback_signals_thread_to_retriever() -> None:
    """The weighted signals the store returns are handed to the retriever."""
    signals = WeightedSignals(weights={"rec-3": 0.7}, excluded=frozenset({"rec-4"}))
    retriever = FakeRetriever(_batch())
    await GetRecommendations(
        shelf=FakeShelf("fp-1"),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(),
        classifier=FakeClassifier(),
        feedback=FakeFeedback(state_hash="fbhash", signals=signals),
        limit=10,
    ).execute("u-1")
    assert retriever.last_kwargs["feedback"] == signals


async def test_feedback_state_busts_the_cache_key() -> None:
    """No feedback → bare fingerprint (back-compat); any signal → distinct key."""

    async def key_for(state_hash: str) -> str:
        repo = FakeRepository()
        await GetRecommendations(
            shelf=FakeShelf("fp-1"),
            retriever=FakeRetriever(_batch()),
            read_works=FakeReadWorks(),
            rationales=FakeRationales(),
            repository=repo,
            classifier=FakeClassifier(),
            feedback=FakeFeedback(state_hash=state_hash),
            limit=10,
        ).execute("u-1")
        assert repo.replaced is not None
        return repo.replaced[0]

    none = await key_for("")  # no feedback
    liked = await key_for("hash-a")
    changed = await key_for("hash-b")

    assert none == "fp-1"  # unchanged from pre-P1 (back-compat)
    assert liked != none  # a press busts the key
    assert changed != liked  # a different feedback state busts again


# ── cold-start (§8.3.3) ─────────────────────────────────────────


def _cold_batch() -> CandidateBatch:
    return CandidateBatch(
        liked_books=(),
        candidates=(Candidate(record_id="rec-7", title="Patria", author="Aramburu", score=0.74),),
    )


async def test_cold_start_infers_and_retrieves_when_nothing_matched() -> None:
    """fingerprint None but a non-empty raw shelf → LLM infers taste → KNN."""
    repository = FakeRepository()
    retriever = FakeRetriever(_batch(), cold_start_batch=_cold_batch())
    classifier = FakeClassifier(
        ColdStartProfile(descriptor="novela histórica española", tastes=("novela histórica",))
    )
    result = await GetRecommendations(
        shelf=FakeShelf(None, raw_shelf=("Patria — Aramburu", "Los pilares de la tierra")),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=repository,
        classifier=classifier,
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")

    assert isinstance(result, Ok)
    assert result.value.cold_start is True
    assert result.value.inferred_tastes == ("novela histórica",)
    assert [r.record_id for r in result.value.recommendations] == ["rec-7"]
    assert retriever.cold_start_calls == 1
    assert retriever.calls == 0  # never used the taste-centroid path
    assert repository.replaced is not None
    assert repository.replaced_tastes == ("novela histórica",)  # persisted with the batch


async def test_cold_start_cache_hit_returns_persisted_tastes() -> None:
    """A cold-start cache hit re-surfaces the stored chips (no LLM, no retrieval)."""
    cached = (Recommendation(record_id="rec-7", score=0.74, rationale=None),)
    retriever = FakeRetriever(_batch(), cold_start_batch=_cold_batch())
    classifier = FakeClassifier(ColdStartProfile(descriptor="d", tastes=("ignored",)))
    result = await GetRecommendations(
        shelf=FakeShelf(None, raw_shelf=("Patria — Aramburu",)),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(
            cached=cached, cached_tastes=("novela histórica", "guerra civil")
        ),
        classifier=classifier,
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")

    assert isinstance(result, Ok)
    assert result.value.cold_start is True
    assert result.value.recommendations == cached
    # The chips come from the persisted batch, not a fresh LLM read.
    assert result.value.inferred_tastes == ("novela histórica", "guerra civil")
    assert retriever.cold_start_calls == 0


async def test_cold_start_falls_back_to_empty_profile_when_llm_down() -> None:
    """A non-empty shelf but the classifier returns None → today's behaviour."""
    retriever = FakeRetriever(_batch(), cold_start_batch=_cold_batch())
    result = await GetRecommendations(
        shelf=FakeShelf(None, raw_shelf=("Algún libro",)),
        retriever=retriever,
        read_works=FakeReadWorks(),
        rationales=FakeRationales(),
        repository=FakeRepository(),
        classifier=FakeClassifier(None),  # LLM unavailable
        feedback=FakeFeedback(),
        limit=10,
    ).execute("u-1")

    assert result == Err(RecommendationsError.EMPTY_PROFILE)
    assert retriever.cold_start_calls == 0


async def test_cold_start_cache_key_busts_when_shelf_changes() -> None:
    """The cold-start cache key is derived from the raw titles, so a changed
    shelf regenerates."""

    async def key_for(raw_shelf: tuple[str, ...]) -> str:
        repo = FakeRepository()
        await GetRecommendations(
            shelf=FakeShelf(None, raw_shelf=raw_shelf),
            retriever=FakeRetriever(_batch(), cold_start_batch=_cold_batch()),
            read_works=FakeReadWorks(),
            rationales=FakeRationales(),
            repository=repo,
            classifier=FakeClassifier(ColdStartProfile(descriptor="d")),
            feedback=FakeFeedback(),
            limit=10,
        ).execute("u-1")
        assert repo.replaced is not None
        return repo.replaced[0]

    one = await key_for(("Patria — Aramburu",))
    two = await key_for(("Patria — Aramburu", "Otra novela"))
    assert one != two


async def test_cold_start_takes_the_feedback_into_account() -> None:
    """A book dismissed from a cold-start list must not be in the next one."""
    signals = WeightedSignals(excluded=frozenset({"rec-7"}))

    async def run(feedback: FakeFeedback) -> tuple[str, object]:
        repo = FakeRepository()
        retriever = FakeRetriever(_batch(), cold_start_batch=_cold_batch())
        await GetRecommendations(
            shelf=FakeShelf(None, raw_shelf=("Patria — Aramburu",)),
            retriever=retriever,
            read_works=FakeReadWorks(),
            rationales=FakeRationales(),
            repository=repo,
            classifier=FakeClassifier(ColdStartProfile(descriptor="d")),
            feedback=feedback,
            limit=10,
        ).execute("u-1")
        assert repo.replaced is not None
        return repo.replaced[0], retriever.last_kwargs["feedback"]

    before, _ = await run(FakeFeedback())
    after, passed = await run(FakeFeedback(state_hash="read", signals=signals))
    assert after != before
    assert passed == signals


async def test_a_book_read_under_another_title_gives_its_place_to_the_next() -> None:
    """«Fundación» for who has read «Foundation»."""
    candidates = tuple(Candidate(f"rec-{n}", f"Libro {n}", None, 1 - n / 10) for n in range(4))
    for shelf in (FakeShelf("fp-1"), FakeShelf(None, raw_shelf=("Foundation — Asimov",))):
        batch = CandidateBatch(liked_books=(), candidates=candidates)
        retriever = FakeRetriever(batch, cold_start_batch=batch)
        result = await GetRecommendations(
            shelf=shelf,
            retriever=retriever,
            read_works=FakeReadWorks("rec-1"),
            rationales=FakeRationales(),
            repository=FakeRepository(),
            classifier=FakeClassifier(ColdStartProfile(descriptor="d")),
            feedback=FakeFeedback(),
            limit=2,
        ).execute("u-1")
        assert isinstance(result, Ok)
        assert [r.record_id for r in result.value.recommendations] == ["rec-0", "rec-2"]
