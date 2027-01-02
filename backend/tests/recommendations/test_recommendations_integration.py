"""Integration tests for the recommendations Postgres adapters.

Real Postgres via testcontainers. Seeds a small catalogue with hand-crafted
1024-d embeddings whose geometry makes the expected ranking obvious: the
anchor points along axis 0, one candidate sits close to it, another sits
orthogonal (far), and a third close record is already on the shelf and must
therefore never be recommended.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from sqlalchemy import event, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable
    from uuid import UUID

from bibliohack.catalog.infrastructure.absysnet.parser import ParsedRecord
from bibliohack.catalog.infrastructure.postgres.catalog_ingest_repository import (
    PostgresCatalogIngestRepository,
)
from bibliohack.catalog.infrastructure.postgres.embedding_repository import (
    PostgresEmbeddingRepository,
)
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.identity.domain.user import Email, PasswordHash, User
from bibliohack.identity.infrastructure.postgres.user_repository import PostgresUserRepository
from bibliohack.ops.domain.database_access import API_ACCESS
from bibliohack.reading_history.application.ports import ShelfEntryData
from bibliohack.reading_history.domain.shelf import MatchVia, Shelf
from bibliohack.reading_history.infrastructure.postgres.shelf_repository import (
    PostgresShelfRepository,
)
from bibliohack.recommendations.domain.feedback import FeedbackSignal
from bibliohack.recommendations.domain.recommendation import Recommendation
from bibliohack.recommendations.infrastructure.postgres import recommendation_repository
from bibliohack.recommendations.infrastructure.postgres.recommendation_repository import (
    PostgresCandidateRetriever,
    PostgresFeedbackStore,
    PostgresRecommendationRepository,
    PostgresShelfTasteReader,
)
from tests.api_role import grant_api_access

pytestmark = pytest.mark.integration

_DIM = 1024


def _vector(**components: float) -> list[float]:
    """A 1024-d vector with the given axis→value components ("a0", "a1", …)."""
    vector = [0.0] * _DIM
    for axis, value in components.items():
        vector[int(axis[1:])] = value
    return vector


@pytest_asyncio.fixture(scope="module")
async def postgres_container() -> AsyncIterator[PostgresContainer]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        yield container
    finally:
        container.stop()


@pytest_asyncio.fixture(scope="module")
async def applied_db(postgres_container: PostgresContainer) -> AsyncIterator[str]:
    sync_url = postgres_container.get_connection_url().replace(
        "postgresql+psycopg2", "postgresql+psycopg"
    )
    async_url = postgres_container.get_connection_url().replace(
        "postgresql+psycopg2", "postgresql+asyncpg"
    )
    backend_root = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(backend_root / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_root / "alembic"))
    os.environ["DATABASE_URL"] = async_url
    os.environ["DATABASE_URL_SYNC"] = sync_url
    from bibliohack.shared.infrastructure.settings import get_settings

    get_settings.cache_clear()
    command.upgrade(alembic_cfg, "head")
    await grant_api_access(async_url)
    yield async_url


@pytest_asyncio.fixture
async def session(applied_db: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(applied_db, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as setup, setup.begin():
        await setup.execute(
            text(
                "TRUNCATE bibliographic_records, users, shelf_entries, "
                "recommendations, recommendation_feedback CASCADE"
            )
        )
    async with factory() as s, s.begin():
        yield s
    await engine.dispose()


async def _seed_record(
    session: AsyncSession, titn: int, title: str, embedding: list[float]
) -> UUID:
    await PostgresCatalogIngestRepository(session).persist_parsed_record(
        parsed=ParsedRecord(
            titn=titn,
            title=title,
            authors=(f"Autora {'x' * titn},",),  # one each: an author has two places at most
            isbns=(),
            record_type="a",
            bibliographic_level="m",
        ),
        copies=[],
        source_url=f"https://example.test/?TITN={titn}",
        source_hash=bytes([titn]) * 32,
    )
    record_id = (
        await session.execute(
            select(BibliographicRecordModel.id).where(BibliographicRecordModel.titn == titn)
        )
    ).scalar_one()
    await PostgresEmbeddingRepository(session).store_embedding(record_id, embedding)
    return record_id


async def _seed_reader_with_shelf(session: AsyncSession, anchor_ids: list[UUID]) -> str:
    user = User.register(
        email=Email("reader@example.com"), password_hash=PasswordHash("$argon2id$fake")
    )
    await PostgresUserRepository(session).add(user)
    shelf = PostgresShelfRepository(session)
    for index, record_id in enumerate(anchor_ids):
        await shelf.upsert_entry(
            ShelfEntryData(
                user_id=str(user.id),
                source="goodreads",
                source_book_id=f"g{index}",
                title=f"Libro {index}",
                author=None,
                isbn_13=None,
                shelf=Shelf.READ,
                rating=5,
                review=None,
                date_read=date(2026, 1, 1),
                date_added=None,
                matched_record_id=str(record_id),
                matched_via=MatchVia.ISBN,
            )
        )
    return str(user.id)


async def test_retriever_ranks_by_taste_and_never_recommends_the_shelf(
    session: AsyncSession,
) -> None:
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    near = await _seed_record(session, 2, "El cercano", _vector(a0=0.9, a1=0.1))
    far = await _seed_record(session, 3, "El lejano", _vector(a5=1.0))
    owned_near = await _seed_record(session, 4, "Ya leído", _vector(a0=0.95, a1=0.05))
    user_id = await _seed_reader_with_shelf(session, [anchor, owned_near])

    batch = await PostgresCandidateRetriever(session).retrieve(user_id, limit=10)

    returned = [candidate.record_id for candidate in batch.candidates]
    assert returned == [str(near), str(far)]  # nearest first; shelf books excluded
    assert str(anchor) not in returned
    assert str(owned_near) not in returned
    assert batch.candidates[0].score > batch.candidates[1].score
    assert any("El anclado" in liked for liked in batch.liked_books)


async def test_feedback_dislike_hard_excludes_the_record(session: AsyncSession) -> None:
    """A disliked candidate never resurfaces, however close its taste (§4)."""
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    near = await _seed_record(session, 2, "El cercano", _vector(a0=0.9, a1=0.1))
    far = await _seed_record(session, 3, "El lejano", _vector(a5=1.0))
    user_id = await _seed_reader_with_shelf(session, [anchor])

    store = PostgresFeedbackStore(session)
    retriever = PostgresCandidateRetriever(session)

    # Baseline: the near record is the top pick.
    baseline = await retriever.retrieve(user_id, limit=10)
    assert [c.record_id for c in baseline.candidates] == [str(near), str(far)]

    # Dislike it → gone, even though it is the closest to the taste centroid.
    await store.record(user_id, str(near), FeedbackSignal.DISLIKE)
    signals = await store.weighted_signals(user_id)
    after = await retriever.retrieve(user_id, limit=10, feedback=signals)
    returned = [c.record_id for c in after.candidates]
    assert str(near) not in returned
    assert returned == [str(far)]


async def test_feedback_more_like_this_pulls_the_ranking(session: AsyncSession) -> None:
    """«Más como esto» bends the centroid toward the liked record's region (§4)."""
    # cand_near leans toward the anchor's axis but not overwhelmingly, so a
    # single +0.7 like on the orthogonal cand_alt is enough to tip the order:
    # baseline cos(near)=0.6 > cos(alt)=0; after the like the centroid points
    # at (a0=1, a2=0.7) → cos(alt)=0.57 > cos(near)=0.49.
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    cand_near = await _seed_record(session, 2, "Afín al ancla", _vector(a0=0.6, a1=0.8))
    cand_alt = await _seed_record(session, 3, "Otro rumbo", _vector(a2=1.0))
    user_id = await _seed_reader_with_shelf(session, [anchor])

    store = PostgresFeedbackStore(session)
    retriever = PostgresCandidateRetriever(session)

    # Baseline: cand_near (aligned with the anchor) outranks the orthogonal one.
    baseline = await retriever.retrieve(user_id, limit=10)
    assert [c.record_id for c in baseline.candidates] == [str(cand_near), str(cand_alt)]

    # Like the orthogonal one → the centroid shifts toward it and it climbs.
    await store.record(user_id, str(cand_alt), FeedbackSignal.MORE_LIKE_THIS)
    signals = await store.weighted_signals(user_id)
    after = await retriever.retrieve(user_id, limit=10, feedback=signals)
    assert next(c.record_id for c in after.candidates) == str(cand_alt)


async def test_feedback_state_hash_changes_with_each_signal(session: AsyncSession) -> None:
    """Empty until a signal; a new latest-signal changes the digest (cache bust)."""
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    near = await _seed_record(session, 2, "El cercano", _vector(a0=0.9))
    user_id = await _seed_reader_with_shelf(session, [anchor])
    store = PostgresFeedbackStore(session)

    assert await store.state_hash(user_id) == ""  # no feedback yet

    await store.record(user_id, str(near), FeedbackSignal.LIKE)
    liked = await store.state_hash(user_id)
    assert liked != ""

    # Latest-signal-wins: flipping the same record to a dislike changes the hash.
    await store.record(user_id, str(near), FeedbackSignal.DISLIKE)
    flipped = await store.state_hash(user_id)
    assert flipped != liked

    weighted = await store.weighted_signals(user_id)
    assert weighted.weights == {str(near): -0.5}  # only the latest signal counts
    assert str(near) in weighted.excluded


async def test_fingerprint_exists_only_with_matches_and_tracks_changes(
    session: AsyncSession,
) -> None:
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    reader = PostgresShelfTasteReader(session)

    user = User.register(email=Email("a@example.com"), password_hash=PasswordHash("h"))
    await PostgresUserRepository(session).add(user)
    assert await reader.fingerprint(str(user.id)) is None  # empty shelf

    shelf = PostgresShelfRepository(session)
    entry = ShelfEntryData(
        user_id=str(user.id),
        source="goodreads",
        source_book_id="g1",
        title="Libro",
        author=None,
        isbn_13=None,
        shelf=Shelf.READ,
        rating=3,
        review=None,
        date_read=None,
        date_added=None,
        matched_record_id=str(anchor),
        matched_via=MatchVia.ISBN,
    )
    await shelf.upsert_entry(entry)
    first = await reader.fingerprint(str(user.id))
    assert first is not None

    # A rating change must change the fingerprint (cache invalidation).
    from dataclasses import replace

    await shelf.upsert_entry(replace(entry, rating=5))
    second = await reader.fingerprint(str(user.id))
    assert second is not None
    assert second != first


async def test_repository_cache_round_trip_is_keyed_and_per_user(session: AsyncSession) -> None:
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    near = await _seed_record(session, 2, "El cercano", _vector(a0=0.9))
    user_id = await _seed_reader_with_shelf(session, [anchor])
    repo = PostgresRecommendationRepository(session)

    batch = (Recommendation(record_id=str(near), score=0.91, rationale="Te irá bien."),)
    await repo.replace(user_id, "fp-1", batch, inferred_tastes=("novela negra",))

    hit = await repo.get_cached(user_id, "fp-1")
    assert hit is not None
    assert hit.recommendations == batch
    assert hit.inferred_tastes == ("novela negra",)  # tastes survive the round trip
    assert await repo.get_cached(user_id, "fp-STALE") is None

    other = User.register(email=Email("other@example.com"), password_hash=PasswordHash("h"))
    await PostgresUserRepository(session).add(other)
    assert await repo.get_cached(str(other.id), "fp-1") is None  # never another user's batch

    # A taste-centroid batch carries no chips → NULL column → empty tastes.
    await repo.replace(user_id, "fp-2", batch)
    centroid_hit = await repo.get_cached(user_id, "fp-2")
    assert centroid_hit is not None
    assert centroid_hit.inferred_tastes == ()

    # replace drops the old batch wholesale.
    await repo.replace(user_id, "fp-3", ())
    assert await repo.get_cached(user_id, "fp-2") is None


# ── The nearest-neighbour step ─────────────────────────────────


_HALF_INDEX = "ix_bibrec_embedding_hnsw_half"


class _Embedder:
    """Points every descriptor at axis 0."""

    def embed_query(self, text: str) -> list[float]:
        return _vector(a0=1.0)


async def _hold(session: AsyncSession, record_id: UUID, branch: str) -> None:
    await session.execute(
        text("INSERT INTO branches (code, name) VALUES (:b, 'Biblioteca') ON CONFLICT DO NOTHING"),
        {"b": branch},
    )
    await session.execute(
        text("INSERT INTO copies (id, record_id, branch_code) VALUES (gen_random_uuid(), :r, :b)"),
        {"r": record_id, "b": branch},
    )


async def _knn_plans(session: AsyncSession, run: Awaitable[object]) -> list[str]:
    """Await `run`; return the plan of each statement that measured `<=>`.

    Three rows would always be seq-scanned and sorted. Pricing both out asks
    whether the index *can* serve the statement.
    """
    captured: list[tuple[str, tuple[object, ...]]] = []

    def _grab(
        _conn: object,
        _cursor: object,
        statement: str,
        parameters: tuple[object, ...],
        _context: object,
        _executemany: bool,
    ) -> None:
        if "<=>" in statement:
            captured.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", _grab)
    try:
        await run
    finally:
        event.remove(Engine, "before_cursor_execute", _grab)
    conn = await session.connection()
    for guc in ("enable_seqscan", "enable_sort", "enable_incremental_sort"):
        await conn.exec_driver_sql(f"SET LOCAL {guc} = off")
    return [
        "\n".join(row[0] for row in await conn.exec_driver_sql("EXPLAIN " + sql, params))
        for sql, params in captured
    ]


@pytest.mark.parametrize("nearby_only", [False, True])
async def test_the_taste_ranking_is_served_by_the_hnsw_index(
    session: AsyncSession, nearby_only: bool
) -> None:
    """2027-01-01: ordering by (distance, titn) made Postgres read every vector,
    over the API's 30 s limit, so a new list of recommendations failed."""
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    for titn in range(2, 2 + recommendation_repository._POOL_FACTOR):  # a full first read
        near = await _seed_record(session, titn, f"Cercano {titn}", _vector(a0=0.9, a1=0.1))
        await _hold(session, near, "HU01")
    user_id = await _seed_reader_with_shelf(session, [anchor])

    plans = await _knn_plans(
        session,
        PostgresCandidateRetriever(session).retrieve(
            user_id, limit=1, followed_branch_codes=["HU01"], nearby_only=nearby_only
        ),
    )

    assert len(plans) == 1
    assert _HALF_INDEX in plans[0], plans[0]


async def test_the_cold_start_ranking_is_served_by_the_hnsw_index(session: AsyncSession) -> None:
    await _seed_record(session, 1, "El cercano", _vector(a0=0.9, a1=0.1))

    plans = await _knn_plans(
        session,
        PostgresCandidateRetriever(session, embedder=_Embedder()).retrieve_cold_start(
            str(uuid4()), "novela", limit=1
        ),
    )

    assert len(plans) == 1
    assert _HALF_INDEX in plans[0], plans[0]


async def test_cold_start_ranks_by_distance_and_then_by_titn(session: AsyncSession) -> None:
    far = await _seed_record(session, 1, "El lejano", _vector(a5=1.0))
    twin_b = await _seed_record(session, 3, "Gemelo B", _vector(a0=0.9, a1=0.1))
    twin_a = await _seed_record(session, 2, "Gemelo A", _vector(a0=0.9, a1=0.1))

    batch = await PostgresCandidateRetriever(session, embedder=_Embedder()).retrieve_cold_start(
        str(uuid4()), "novela", limit=10
    )

    assert [c.record_id for c in batch.candidates] == [str(twin_a), str(twin_b), str(far)]
    assert batch.candidates[0].author == "Autora xx,"


async def test_nearby_only_returns_what_the_followed_libraries_hold(session: AsyncSession) -> None:
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    await _seed_record(session, 2, "De nadie", _vector(a0=0.95, a1=0.05))
    here = await _seed_record(session, 3, "El de aquí", _vector(a0=0.9, a1=0.1))
    elsewhere = await _seed_record(session, 4, "El de allí", _vector(a0=0.9, a1=0.2))
    await _hold(session, here, "HU01")
    await _hold(session, elsewhere, "SE01")
    user_id = await _seed_reader_with_shelf(session, [anchor])

    batch = await PostgresCandidateRetriever(session).retrieve(
        user_id, limit=10, followed_branch_codes=["HU01"], nearby_only=True
    )

    assert [c.record_id for c in batch.candidates] == [str(here)]
    assert batch.candidates[0].score <= 1.0


async def test_a_followed_library_lifts_a_record_over_a_slightly_closer_one(
    session: AsyncSession,
) -> None:
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    closer = await _seed_record(session, 2, "Más afín", _vector(a0=0.8, a1=0.6))
    held = await _seed_record(session, 3, "En tu biblioteca", _vector(a0=0.78, a1=0.6258))
    await _hold(session, held, "HU01")
    user_id = await _seed_reader_with_shelf(session, [anchor])

    async def top(codes: list[str] | None) -> str:
        batch = await PostgresCandidateRetriever(session).retrieve(
            user_id, limit=1, followed_branch_codes=codes
        )
        return batch.candidates[0].record_id

    assert await top(None) == str(closer)
    assert await top(["HU01"]) == str(held)


async def test_nearby_only_finds_the_few_books_of_a_tiny_library(
    session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The index walk gives up after a number of records. What a library of a
    hundred books holds may all lie beyond it; then those books are ranked
    directly. Here the walk gives up at once."""
    monkeypatch.setattr(recommendation_repository, "KNN_EF_SEARCH", 1)
    monkeypatch.setattr(recommendation_repository, "_NEARBY_SCAN_TUPLES", 1)
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    for titn in range(2, 30):
        await _seed_record(session, titn, f"Ajeno {titn}", _vector(a0=1.0, a1=titn / 100))
    here = await _seed_record(session, 40, "El de aquí", _vector(a5=1.0))
    await _hold(session, here, "HU01")
    user_id = await _seed_reader_with_shelf(session, [anchor])
    for guc in ("enable_seqscan", "enable_sort"):
        await session.execute(text(f"SET LOCAL {guc} = off"))

    batch = await PostgresCandidateRetriever(session).retrieve(
        user_id, limit=5, followed_branch_codes=["HU01"], nearby_only=True
    )

    assert [c.record_id for c in batch.candidates] == [str(here)]


async def test_the_api_role_can_recommend_and_take_feedback(session: AsyncSession) -> None:
    """Everything a request for recommendations does, with the rights it has in production."""
    anchor = await _seed_record(session, 1, "El anclado", _vector(a0=1.0))
    near = await _seed_record(session, 2, "El cercano", _vector(a0=0.9, a1=0.1))
    user_id = await _seed_reader_with_shelf(session, [anchor])
    await session.execute(text(f"SET LOCAL ROLE {API_ACCESS.role}"))

    batch = await PostgresCandidateRetriever(session).retrieve(user_id, limit=10)
    books = (Recommendation(record_id=str(near), score=0.9, rationale="Te irá bien."),)
    repo = PostgresRecommendationRepository(session)
    await repo.replace(user_id, "fp-1", books)
    await repo.replace(user_id, "fp-2", books)  # deletes the first batch
    await PostgresFeedbackStore(session).record(user_id, str(near), FeedbackSignal.DISLIKE)

    assert [c.record_id for c in batch.candidates] == [str(near)]
    assert await repo.get_cached(user_id, "fp-2") is not None
