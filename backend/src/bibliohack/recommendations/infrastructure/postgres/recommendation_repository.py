"""Postgres adapters: recommendation cache, shelf fingerprint, candidate engine.

Three small classes over one session:

- `PostgresRecommendationRepository` — the per-user cache (`recommendations`).
- `PostgresShelfTasteReader` — SHA-256 over the shelf's recommendation-relevant
  columns; the cache key that makes invalidation event-free.
- `PostgresCandidateRetriever` — the engine: average the embeddings of the
  user's best-loved matched books into a taste centroid (Python-side mean —
  a profile is ≤50 vectors, no need for in-DB aggregation), then pgvector
  cosine KNN over the catalogue, excluding the whole shelf, with the same
  literary scope filter search uses. The catalogue has a record per edition, so
  exclusions and the final list go by work (`catalog/domain/work.py`).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections import Counter
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import structlog
from sqlalchemy import delete, func, not_, select, text
from sqlalchemy.orm import selectinload, undefer

from bibliohack.catalog.domain.literary_profile import (
    default_scope_audiences,
    default_scope_forms,
)
from bibliohack.catalog.domain.work import Work, WorkSet
from bibliohack.catalog.infrastructure.postgres.knn_sql import (
    KNN_EF_SEARCH,
    cosine_distance_to,
    prepare_index_walk,
)
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.holdings.infrastructure.postgres.models import CopyModel
from bibliohack.reading_history.infrastructure.postgres.models import ShelfEntryModel
from bibliohack.recommendations.application.ports import (
    CachedBatch,
    Candidate,
    CandidateBatch,
    WeightedSignals,
)
from bibliohack.recommendations.domain.feedback import FeedbackSignal
from bibliohack.recommendations.domain.recommendation import Recommendation
from bibliohack.recommendations.infrastructure.postgres.models import (
    RecommendationFeedbackModel,
    RecommendationModel,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from sqlalchemy import Row, Select
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    # (record, distance), and (title, author, matched_record_id, rating).
    _Neighbour = Row[tuple[BibliographicRecordModel, float]]
    _ShelfBook = Row[tuple[str, str | None, UUID | None, int | None]]
    _Conditions = Sequence[ColumnElement[bool]]

    from bibliohack.catalog.application.ports import Embedder

# Profile size cap: enough signal for a stable centroid, small enough that
# one reader's giant shelf can't make profile-building expensive.
_MAX_PROFILE_BOOKS = 50

# Library-aware ranking (L4). In boost mode we pull a wider KNN pool, add a
# small bump to candidates borrowable in followed branches, then re-rank and
# trim — so nearby titles surface without letting library availability override
# taste similarity. Deliberately small, mirroring the canon relevance boost.
_LIBRARY_BOOST = 0.05

# Records read per round for a list of `limit` works: most are editions of one
# work, or of a book the reader has.
_POOL_FACTOR = 5
_MAX_POOL = 200

# A reader of one author's books gets that author at the top of the whole ranking:
# on 2027-01-01 the 200 nearest records to one shelf were by two authors. Once an
# author has these places, the next round leaves their records out.
_MAX_PER_AUTHOR = 2
_MAX_ROUNDS = 6

# «Only nearby» walks the index past everything the followed libraries don't
# hold, and pgvector gives up after 20,000 records. Measured on the NAS on
# 2027-01-01 against the exact answer, in libraries with 100 to 1,000 books to
# recommend: a walk of 100,000 found 5 to 11 of the 12 nearest; one of 400,000,
# 11 or 12, in 1 to 5 s. Larger libraries fill the page long before that.
# The ids held are hashed once; those of the largest library (230,000 copies)
# don't fit in the default 4 MB.
_NEARBY_SCAN_TUPLES = 400_000
_NEARBY_WALK_SETTINGS = (
    "SET LOCAL hnsw.scan_mem_multiplier = 2",
    "SET LOCAL work_mem = '64MB'",
)

# Feedback → centroid weights (chat-recs P1, §4). Constants, not settings: tune
# them from impressions→reads data, never by intuition. `not_interested` carries
# no weight (it's "not now", not "not my taste") — it only hard-excludes. The
# `read_rating` weights (+1.2 / -0.6) arrive with P2's mark-read loop.
_FEEDBACK_WEIGHTS: dict[FeedbackSignal, float] = {
    FeedbackSignal.LIKE: 0.7,
    FeedbackSignal.MORE_LIKE_THIS: 0.7,
    FeedbackSignal.DISLIKE: -0.5,
    FeedbackSignal.NOT_INTERESTED: 0.0,
    FeedbackSignal.READ: 0.0,
}
# Latest signals in these states are dropped from every batch, similarity aside.
_EXCLUDING_SIGNALS = frozenset(
    {FeedbackSignal.DISLIKE, FeedbackSignal.NOT_INTERESTED, FeedbackSignal.READ}
)
# Stable digest for "this user has given no feedback" — keeps their cache key
# identical to the pre-P1 shelf fingerprint (no needless regeneration).
_EMPTY_FEEDBACK_HASH = ""
# Part of the cache key: change it when the engine would give another list for
# the same shelf, so the stored ones are not served.
_ENGINE_VERSION = b"works, 2 per author, full list\n"


class PostgresRecommendationRepository:
    """Concrete `RecommendationRepository`."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_cached(self, user_id: str, cache_key: str) -> CachedBatch | None:
        rows = (
            (
                await self._session.execute(
                    select(RecommendationModel)
                    .where(
                        RecommendationModel.user_id == UUID(user_id),
                        RecommendationModel.cache_key == cache_key,
                    )
                    .order_by(RecommendationModel.score.desc())
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            # Distinguish "cached empty batch" from "no cache": an empty batch
            # is stored as zero rows, so probe whether ANY row exists for the
            # user with this key… zero rows is also genuinely no-cache. We
            # treat zero rows as no-cache; regenerating an empty batch is
            # cheap (the retriever short-circuits), so the ambiguity is fine.
            return None
        # Tastes are denormalised onto every row of a batch — read one.
        tastes = tuple(rows[0].inferred_tastes or ())
        return CachedBatch(
            recommendations=tuple(
                Recommendation(
                    record_id=str(row.matched_record_id),
                    score=row.score,
                    rationale=row.rationale,
                )
                for row in rows
            ),
            inferred_tastes=tastes,
        )

    async def replace(
        self,
        user_id: str,
        cache_key: str,
        recommendations: Sequence[Recommendation],
        *,
        inferred_tastes: Sequence[str] = (),
    ) -> None:
        await self._session.execute(
            delete(RecommendationModel).where(RecommendationModel.user_id == UUID(user_id))
        )
        tastes = list(inferred_tastes) or None
        for recommendation in recommendations:
            self._session.add(
                RecommendationModel(
                    id=uuid4(),
                    user_id=UUID(user_id),
                    matched_record_id=UUID(recommendation.record_id),
                    score=recommendation.score,
                    rationale=recommendation.rationale,
                    cache_key=cache_key,
                    inferred_tastes=tastes,
                )
            )
        await self._session.flush()


class PostgresFeedbackStore:
    """Concrete `FeedbackStore` — appends signals, reads latest-per-record state.

    The read side is a DISTINCT ON `(record_id)` ordered by `created_at desc`:
    the append-only log keeps history, but only the newest signal per record
    re-weights the centroid or busts the cache.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        user_id: str,
        record_id: str,
        signal: FeedbackSignal,
        *,
        rating: int | None = None,
    ) -> None:
        self._session.add(
            RecommendationFeedbackModel(
                id=uuid4(),
                user_id=UUID(user_id),
                record_id=UUID(record_id),
                signal=str(signal),
                rating=rating,
            )
        )
        await self._session.flush()

    async def _latest_signals(self, user_id: str) -> list[tuple[str, FeedbackSignal]]:
        """(record_id, latest signal) for every record the user has acted on."""
        rows = (
            await self._session.execute(
                select(
                    RecommendationFeedbackModel.record_id,
                    RecommendationFeedbackModel.signal,
                )
                .where(RecommendationFeedbackModel.user_id == UUID(user_id))
                .distinct(RecommendationFeedbackModel.record_id)
                .order_by(
                    RecommendationFeedbackModel.record_id,
                    RecommendationFeedbackModel.created_at.desc(),
                )
            )
        ).all()
        out: list[tuple[str, FeedbackSignal]] = []
        for row in rows:
            try:
                out.append((str(row.record_id), FeedbackSignal(row.signal)))
            except ValueError:
                continue  # unknown signal from a newer writer → ignore, don't crash
        return out

    async def state_hash(self, user_id: str) -> str:
        latest = await self._latest_signals(user_id)
        if not latest:
            return _EMPTY_FEEDBACK_HASH
        digest = hashlib.sha256(b"feedback\n")
        for record_id, signal in sorted(latest):
            digest.update(f"{record_id}|{signal}\n".encode())
        return digest.hexdigest()

    async def weighted_signals(self, user_id: str) -> WeightedSignals:
        latest = await self._latest_signals(user_id)
        weights: dict[str, float] = {}
        excluded: set[str] = set()
        for record_id, signal in latest:
            weight = _FEEDBACK_WEIGHTS.get(signal, 0.0)
            if weight:
                weights[record_id] = weight
            if signal in _EXCLUDING_SIGNALS:
                excluded.add(record_id)
        return WeightedSignals(weights=weights, excluded=frozenset(excluded))


class PostgresShelfTasteReader:
    """Concrete `ShelfTasteReader` — fingerprints the shelf state."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def fingerprint(self, user_id: str) -> str | None:
        rows = (
            await self._session.execute(
                select(
                    ShelfEntryModel.source_book_id,
                    ShelfEntryModel.shelf,
                    ShelfEntryModel.rating,
                    ShelfEntryModel.matched_record_id,
                )
                .where(ShelfEntryModel.user_id == UUID(user_id))
                .order_by(ShelfEntryModel.source_book_id)
            )
        ).all()
        if not any(row.matched_record_id is not None for row in rows):
            return None  # no catalogue-matched books → no taste profile
        digest = hashlib.sha256(_ENGINE_VERSION)
        for row in rows:
            digest.update(
                f"{row.source_book_id}|{row.shelf}|{row.rating}|{row.matched_record_id}\n".encode()
            )
        return digest.hexdigest()

    async def raw_shelf(self, user_id: str) -> tuple[str, ...]:
        rows = (
            await self._session.execute(
                select(ShelfEntryModel.title, ShelfEntryModel.author)
                .where(ShelfEntryModel.user_id == UUID(user_id))
                .order_by(ShelfEntryModel.source_book_id)
            )
        ).all()
        return tuple(f"{row.title} — {row.author}" if row.author else row.title for row in rows)


class PostgresCandidateRetriever:
    """Concrete `CandidateRetriever` — centroid + cosine KNN.

    The optional `embedder` powers cold-start retrieval (§8.3.3): embedding an
    LLM-inferred taste descriptor when there's no shelf centroid to build from.
    Taste-based `retrieve` never needs it (it averages stored vectors).
    """

    def __init__(self, session: AsyncSession, *, embedder: Embedder | None = None) -> None:
        self._session = session
        self._embedder = embedder

    async def retrieve(
        self,
        user_id: str,
        *,
        limit: int,
        followed_branch_codes: list[str] | None = None,
        nearby_only: bool = False,
        feedback: WeightedSignals | None = None,
    ) -> CandidateBatch:
        shelf = await self._shelf(UUID(user_id))
        profile_ids = _taste_anchors(shelf)
        if not profile_ids:
            return CandidateBatch(liked_books=(), candidates=())

        anchors = (
            await self._session.execute(
                select(BibliographicRecordModel)
                .where(
                    BibliographicRecordModel.id.in_(profile_ids),
                    BibliographicRecordModel.embedding.is_not(None),
                )
                .options(
                    undefer(BibliographicRecordModel.embedding),
                    selectinload(BibliographicRecordModel.contributors),
                )
            )
        ).scalars()
        anchor_rows = list(anchors)
        if not anchor_rows:
            return CandidateBatch(liked_books=(), candidates=())  # embeddings not ready yet

        # Weighted centroid (chat-recs P1, §4): shelf anchors weigh +1.0 each,
        # then liked/disliked feedback records pull it toward / push it away.
        # The SQL filters embedding IS NOT NULL; the `if` repeats it for mypy.
        weighted = [(list(row.embedding), 1.0) for row in anchor_rows if row.embedding is not None]
        weighted += await self._feedback_vectors(feedback)
        centroid = _weighted_mean(weighted)
        liked_books = tuple(_label(row) for row in anchor_rows)

        # The shelf and every dismissed record are hard-dropped: the records here,
        # and below their other editions. The anchors are already read, and say
        # how the catalogue writes what the shelf may hold in another language.
        known = await self._known_works(shelf, feedback)
        for row in anchor_rows:
            known.add(_work(row))

        codes = followed_branch_codes or None
        recommendable = (
            BibliographicRecordModel.embedding.is_not(None),
            BibliographicRecordModel.id.not_in(_excluded_ids(shelf, feedback)),
            BibliographicRecordModel.audience.in_(default_scope_audiences()),
            BibliographicRecordModel.literary_form.in_(default_scope_forms()),
        )

        async def nearest(size: int, where: _Conditions) -> Sequence[_Neighbour]:
            where = (*recommendable, *where)
            if codes and nearby_only:
                return await self._nearest_held_in(codes, centroid, where=where, limit=size)
            return await self._nearest(centroid, where=where, limit=size)

        # Boost mode re-ranks each pool, so nearby titles a bit further down
        # the taste ranking can surface, and of a work, the edition held nearby.
        boosted_codes = codes if not nearby_only else None
        candidates = await self._distinct_works(
            nearest, shelf=shelf, known=known, limit=limit, boosted_codes=boosted_codes
        )
        return CandidateBatch(liked_books=liked_books, candidates=candidates)

    async def retrieve_cold_start(
        self,
        user_id: str,
        descriptor: str,
        *,
        limit: int,
        feedback: WeightedSignals | None = None,
    ) -> CandidateBatch:
        embedder = self._embedder  # local: keep the None-narrowing across the await
        if embedder is None or not descriptor.strip():
            return CandidateBatch(liked_books=(), candidates=())
        try:
            # Blocking HTTPS call (HF inference) — keep it off the event loop.
            vector = await asyncio.to_thread(embedder.embed_query, descriptor)
        except Exception as exc:  # degrade to empty-profile — never 500 a request
            structlog.get_logger().warning(
                "recommendations.cold_start_embed_failed",
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return CandidateBatch(liked_books=(), candidates=())
        if not vector:
            return CandidateBatch(liked_books=(), candidates=())

        shelf = await self._shelf(UUID(user_id))
        recommendable = (
            BibliographicRecordModel.embedding.is_not(None),
            BibliographicRecordModel.id.not_in(_excluded_ids(shelf, feedback)),
            BibliographicRecordModel.audience.in_(default_scope_audiences()),
            BibliographicRecordModel.literary_form.in_(default_scope_forms()),
        )
        candidates = await self._distinct_works(
            lambda size, where: self._nearest(vector, where=(*recommendable, *where), limit=size),
            shelf=shelf,
            known=await self._known_works(shelf, feedback),
            limit=limit,
        )
        return CandidateBatch(liked_books=(), candidates=candidates)

    async def _distinct_works(
        self,
        nearest: Callable[[int, _Conditions], Awaitable[Sequence[_Neighbour]]],
        *,
        shelf: Sequence[_ShelfBook],
        known: WorkSet,
        limit: int,
        boosted_codes: list[str] | None = None,
    ) -> tuple[Candidate, ...]:
        """The best record of each of the nearest works not in `known`, at most
        `_MAX_PER_AUTHOR` of an author (or without one).

        Goes in rounds: each leaves out the records already read and the authors
        that have their places, until there are `limit` works or no more records.
        """
        size = min(limit * _POOL_FACTOR, _MAX_POOL)
        shelved = [(book.title, Work.of(book.title, book.author)) for book in shelf]
        picked: list[Candidate] = []
        seen = WorkSet()
        places: Counter[frozenset[str]] = Counter()
        read: list[UUID] = []
        full: list[ColumnElement[bool]] = []
        for _ in range(_MAX_ROUNDS):
            rows = await nearest(size, (BibliographicRecordModel.id.not_in(read), *full))
            ids = [row.BibliographicRecordModel.id for row in rows]
            read += ids
            held = await self._held_in(boosted_codes, ids) if boosted_codes else frozenset()
            scored = [(row.BibliographicRecordModel, _score(row, held=held)) for row in rows]
            scored.sort(key=lambda pair: pair[1], reverse=True)  # stable: ties keep their order
            for record, score in scored:
                work = _work(record)
                if work in known or work in seen or places[work.names] >= _MAX_PER_AUTHOR:
                    continue
                seen.add(work)
                places[work.names] += 1
                author = _first_author(record)
                if places[work.names] == _MAX_PER_AUTHOR:
                    full.append(_not_by(author))
                picked.append(
                    Candidate(
                        record_id=str(record.id),
                        title=record.title,
                        author=author,
                        score=score,
                        shelf_by_author=tuple(
                            title for title, book in shelved if work.shares_author_with(book)
                        ),
                    )
                )
            if len(picked) >= limit or len(rows) < size:
                break
        picked.sort(key=lambda candidate: candidate.score, reverse=True)
        return tuple(picked[:limit])

    async def _nearest(
        self, vector: list[float], *, where: Sequence[ColumnElement[bool]], limit: int
    ) -> Sequence[Row[tuple[BibliographicRecordModel, float]]]:
        """The `limit` records nearest to `vector`, by a walk of the HNSW index.

        The inner ORDER BY must be the distance and nothing else, or Postgres
        reads and sorts every vector (over 30 s, the API's limit, until
        2027-01-01). The titn tie-break is applied outside.
        """
        await prepare_index_walk(self._session, ef_search=KNN_EF_SEARCH)
        distance = cosine_distance_to(vector)
        nearest = (
            select(BibliographicRecordModel.id, distance.label("distance"))
            .where(*where)
            .order_by(distance.asc())
            .limit(limit)
        )
        return await self._records_of(nearest)

    async def _nearest_held_in(
        self,
        codes: list[str],
        vector: list[float],
        *,
        where: Sequence[ColumnElement[bool]],
        limit: int,
    ) -> Sequence[Row[tuple[BibliographicRecordModel, float]]]:
        """The nearest records with an active copy in one of `codes`."""
        held = select(CopyModel.record_id).where(
            CopyModel.is_active.is_(True), CopyModel.branch_code.in_(codes)
        )
        for setting in _NEARBY_WALK_SETTINGS:
            await self._session.execute(text(setting))
        await self._session.execute(text(f"SET LOCAL hnsw.max_scan_tuples = {_NEARBY_SCAN_TUPLES}"))
        is_held = BibliographicRecordModel.id.in_(held)
        # `IS true` keeps Postgres from turning the IN into a join that probes
        # `copies` once per record walked (6-9 s cold for a mid-sized library):
        # it reads the ids held once and looks them up in memory.
        found = await self._nearest(vector, where=(*where, is_held.is_(True)), limit=limit)
        if len(found) == limit:
            return found
        # The walk gave up, so these libraries hold little: rank all of it.
        distance = cosine_distance_to(vector)
        return await self._records_of(
            select(BibliographicRecordModel.id, distance.label("distance"))
            .where(*where, is_held)
            .order_by(distance.asc(), BibliographicRecordModel.titn.asc())
            .limit(limit)
        )

    async def _records_of(
        self, ranked: Select[tuple[UUID, float]]
    ) -> Sequence[Row[tuple[BibliographicRecordModel, float]]]:
        """The records of an (id, distance) ranking, nearest first, ties by titn."""
        nearest = ranked.subquery("nearest")
        stmt = (
            select(BibliographicRecordModel, nearest.c.distance)
            .join(nearest, nearest.c.id == BibliographicRecordModel.id)
            .options(selectinload(BibliographicRecordModel.contributors))
            .order_by(nearest.c.distance.asc(), BibliographicRecordModel.titn.asc())
        )
        return (await self._session.execute(stmt)).all()

    async def _held_in(self, codes: list[str], record_ids: list[UUID]) -> frozenset[UUID]:
        """Which of `record_ids` have an active copy in one of `codes`."""
        stmt = select(CopyModel.record_id).where(
            CopyModel.record_id.in_(record_ids),
            CopyModel.is_active.is_(True),
            CopyModel.branch_code.in_(codes),
        )
        return frozenset((await self._session.execute(stmt)).scalars())

    async def _feedback_vectors(
        self, feedback: WeightedSignals | None
    ) -> list[tuple[list[float], float]]:
        """(embedding, weight) for each liked/disliked feedback record (§4).

        Only records that carry a non-zero centroid weight are fetched
        (`not_interested` is exclusion-only). Records without an embedding yet
        are skipped — they still hard-exclude via `excluded`, they just can't
        move the centroid.
        """
        if feedback is None or not feedback.weights:
            return []
        ids = [UUID(rid) for rid in feedback.weights]
        rows = (
            await self._session.execute(
                select(BibliographicRecordModel.id, BibliographicRecordModel.embedding).where(
                    BibliographicRecordModel.id.in_(ids),
                    BibliographicRecordModel.embedding.is_not(None),
                )
            )
        ).all()
        return [
            (list(row.embedding), feedback.weights[str(row.id)])
            for row in rows
            if row.embedding is not None
        ]

    async def _known_works(
        self, shelf: Sequence[_ShelfBook], feedback: WeightedSignals | None
    ) -> WorkSet:
        """What the reader has on the shelf, matched or not, or has dismissed."""
        known = WorkSet(Work.of(book.title, book.author) for book in shelf)
        if feedback is not None and feedback.excluded:
            dismissed = await self._session.execute(
                select(BibliographicRecordModel)
                .where(BibliographicRecordModel.id.in_([UUID(rid) for rid in feedback.excluded]))
                .options(selectinload(BibliographicRecordModel.contributors))
            )
            for record in dismissed.scalars():
                known.add(_work(record))
        return known

    async def _shelf(self, user_id: UUID) -> Sequence[_ShelfBook]:
        """The reader's books, best rated and most recent first."""
        return (
            await self._session.execute(
                select(
                    ShelfEntryModel.title,
                    ShelfEntryModel.author,
                    ShelfEntryModel.matched_record_id,
                    ShelfEntryModel.rating,
                )
                .where(ShelfEntryModel.user_id == user_id)
                .order_by(
                    ShelfEntryModel.rating.desc().nullslast(),
                    ShelfEntryModel.date_read.desc().nullslast(),
                    ShelfEntryModel.date_added.desc().nullslast(),
                )
            )
        ).all()


def _taste_anchors(shelf: Sequence[_ShelfBook]) -> list[UUID]:
    """Loved books (rating ≥ 4); when none is rated that high, any matched book
    counts, so a fresh import without ratings still gets recommendations."""
    matched = [book for book in shelf if book.matched_record_id is not None]
    loved = [book for book in matched if (book.rating or 0) >= 4]
    return [book.matched_record_id for book in (loved or matched)[:_MAX_PROFILE_BOOKS]]


def _excluded_ids(shelf: Sequence[_ShelfBook], feedback: WeightedSignals | None) -> list[UUID]:
    owned = [book.matched_record_id for book in shelf if book.matched_record_id is not None]
    return owned + [UUID(rid) for rid in (feedback.excluded if feedback is not None else ())]


def _not_by(author: str | None) -> ColumnElement[bool]:
    """Records not by `author`, however their dates are printed («Asimov, Isaac (1920-1992)»).

    Written as NOT LIKE because Postgres expects it to keep most rows. It expects
    `strpos(...) = 0` to keep one in 200: with two authors it left the vector index
    and read every record, over 60 s (2027-01-01).
    """
    authors = func.lower(func.coalesce(BibliographicRecordModel.authors_text, ""))
    name = re.split(r"[(\[\d]", author or "", maxsplit=1)[0].strip(" .,").lower()
    return not_(authors.contains(name, autoescape=True)) if name else authors != ""


def _score(row: _Neighbour, *, held: frozenset[UUID]) -> float:
    boost = _LIBRARY_BOOST if row.BibliographicRecordModel.id in held else 0.0
    return round(min(1.0, max(0.0, 1.0 - float(row.distance)) + boost), 4)


def _work(record: BibliographicRecordModel) -> Work:
    return Work.of(record.title, _first_author(record), subtitle=record.subtitle)


def _weighted_mean(weighted: list[tuple[list[float], float]]) -> list[float]:
    """Centroid as a weighted sum, scaled by total |weight| (§4).

    Cosine ranking ignores magnitude, so the divisor is only for numerical
    hygiene; the *direction* is what liked (+) and disliked (-) records bend.
    Falls back to the plain mean when every weight is +1.0 (no feedback), so
    a no-feedback user gets exactly today's centroid.
    """
    total = sum(abs(weight) for _, weight in weighted) or 1.0
    dimensions = len(weighted[0][0])
    sums = [0.0] * dimensions
    for vector, weight in weighted:
        for index, value in enumerate(vector):
            sums[index] += value * weight
    return [value / total for value in sums]


def _first_author(record: BibliographicRecordModel) -> str | None:
    return next((c.name for c in record.contributors if c.role == "author"), None)


def _label(record: BibliographicRecordModel) -> str:
    author = _first_author(record)
    return f"{record.title} — {author}" if author else record.title
