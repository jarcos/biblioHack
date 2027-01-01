"""Recommendations are about works, not catalogue records. Real Postgres."""

# ruff: noqa: F811 — the fixtures are imported from the other integration module.

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

import pytest
from sqlalchemy import select

from bibliohack.catalog.infrastructure.absysnet.parser import ParsedRecord
from bibliohack.catalog.infrastructure.postgres.catalog_ingest_repository import (
    PostgresCatalogIngestRepository,
)
from bibliohack.catalog.infrastructure.postgres.embedding_repository import (
    PostgresEmbeddingRepository,
)
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.reading_history.application.ports import ShelfEntryData
from bibliohack.reading_history.domain.shelf import MatchVia, Shelf
from bibliohack.reading_history.infrastructure.postgres.shelf_repository import (
    PostgresShelfRepository,
)
from bibliohack.recommendations.domain.feedback import FeedbackSignal
from bibliohack.recommendations.infrastructure.postgres.recommendation_repository import (
    PostgresCandidateRetriever,
    PostgresFeedbackStore,
)
from tests.recommendations.test_recommendations_integration import (
    _Embedder,
    _seed_reader_with_shelf,
    _vector,
    applied_db,  # noqa: F401
    postgres_container,  # noqa: F401
    session,  # noqa: F401
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

SHADOW = "La sombra del miedo / Ragnar Jonasson ; traducción del islandés por Kristinn R. Ólafsson."


async def _book(session: AsyncSession, titn: int, title: str, author: str, nearness: float) -> str:
    await PostgresCatalogIngestRepository(session).persist_parsed_record(
        parsed=ParsedRecord(
            titn=titn,
            title=title,
            authors=(author,) if author else (),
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
    await PostgresEmbeddingRepository(session).store_embedding(
        record_id, _vector(a0=nearness, a1=1 - nearness)
    )
    return str(record_id)


async def _shelve_unmatched(session: AsyncSession, user_id: str, title: str, author: str) -> None:
    await PostgresShelfRepository(session).upsert_entry(
        ShelfEntryData(
            user_id=user_id,
            source="goodreads",
            source_book_id="unmatched",
            title=title,
            author=author,
            isbn_13=None,
            shelf=Shelf.READ,
            rating=4,
            review=None,
            date_read=None,
            date_added=None,
            matched_record_id=None,
            matched_via=MatchVia.NONE,
        )
    )


async def _recommended(session: AsyncSession, user_id: str, limit: int = 10) -> list[str]:
    signals = await PostgresFeedbackStore(session).weighted_signals(user_id)
    batch = await PostgresCandidateRetriever(session).retrieve(
        user_id, limit=limit, feedback=signals
    )
    return [c.record_id for c in batch.candidates]


async def test_another_edition_of_a_shelf_book_is_not_recommended(session: AsyncSession) -> None:
    owned = await _book(session, 1, SHADOW, "Jónasson, Ragnar.", 1.0)
    edition = await _book(session, 2, "La sombra del miedo.", "Jónasson, Ragnar (1976-)", 0.9)
    user_id = await _seed_reader_with_shelf(session, [UUID(owned)])
    assert edition not in await _recommended(session, user_id)


async def test_a_shelf_book_without_a_catalogue_match_is_not_recommended(
    session: AsyncSession,
) -> None:
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    read = await _book(session, 2, SHADOW, "Jónasson, Ragnar.", 0.9)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    shelf = PostgresShelfRepository(session)
    title, author = "La sombra del miedo (Dark Iceland, #1)", "Ragnar Jónasson"
    match = await shelf.match_title_author(title, author)
    assert match is None  # today's matcher misses it: this is how it gets there
    await _shelve_unmatched(session, user_id, title, author)
    assert read not in await _recommended(session, user_id)


@pytest.mark.parametrize("signal", [FeedbackSignal.NOT_INTERESTED, FeedbackSignal.READ])
async def test_a_dismissed_book_does_not_return_in_another_edition(
    session: AsyncSession, signal: FeedbackSignal
) -> None:
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    dismissed = await _book(session, 2, SHADOW, "Jónasson, Ragnar.", 0.9)
    edition = await _book(session, 3, "La sombra del miedo.", "Jónasson, Ragnar.", 0.8)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    await PostgresFeedbackStore(session).record(user_id, dismissed, signal)
    recommended = await _recommended(session, user_id)
    assert dismissed not in recommended
    assert edition not in recommended


async def test_editions_of_one_work_take_a_single_place(session: AsyncSession) -> None:
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    first = await _book(session, 2, SHADOW, "Jónasson, Ragnar.", 0.9)
    await _book(session, 3, "La sombra del miedo.", "Jónasson, Ragnar.", 0.85)
    await _book(session, 4, SHADOW, "Jónasson, Ragnar.", 0.8)
    other = await _book(session, 5, "La isla / Ragnar Jónasson.", "Jónasson, Ragnar.", 0.7)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    assert await _recommended(session, user_id, limit=2) == [first, other]


async def test_a_work_with_many_editions_does_not_leave_the_list_short(
    session: AsyncSession,
) -> None:
    """The first read finds editions of one work only: a wider one fills the list."""
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    first = await _book(session, 2, SHADOW, "Jónasson, Ragnar.", 0.9)
    for titn in range(3, 15):
        await _book(session, titn, SHADOW, "Jónasson, Ragnar.", 0.89)
    other = await _book(session, 20, "La isla / Ragnar Jónasson.", "Jónasson, Ragnar.", 0.7)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    assert await _recommended(session, user_id, limit=2) == [first, other]


async def test_the_first_list_of_a_new_reader_leaves_out_shelf_and_dismissed(
    session: AsyncSession,
) -> None:
    read = await _book(session, 1, SHADOW, "Jónasson, Ragnar.", 0.9)
    dismissed = await _book(session, 2, "Niebla en el alma.", "Jónasson, Ragnar.", 0.85)
    first = await _book(session, 3, "La isla / Ragnar Jónasson.", "Jónasson, Ragnar.", 0.8)
    await _book(session, 4, "La isla.", "Jónasson, Ragnar.", 0.7)
    user_id = await _seed_reader_with_shelf(session, [])
    await _shelve_unmatched(session, user_id, "La sombra del miedo", "Ragnar Jónasson")
    store = PostgresFeedbackStore(session)
    await store.record(user_id, dismissed, FeedbackSignal.READ)

    batch = await PostgresCandidateRetriever(session, embedder=_Embedder()).retrieve_cold_start(
        user_id, "novela negra", limit=10, feedback=await store.weighted_signals(user_id)
    )

    assert [c.record_id for c in batch.candidates] == [first]
    assert read not in [c.record_id for c in batch.candidates]


async def test_an_author_takes_two_places_at_most(session: AsyncSession) -> None:
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    nemesis = await _book(session, 2, "Némesis.", "Asimov, Isaac (1920-1992)", 0.9)
    azazel = await _book(session, 3, "Azazel.", "Asimov, Isaac.", 0.88)
    await _book(session, 4, "Anochecer.", "Asimov, Isaac (1920-1992)", 0.86)
    ubik = await _book(session, 5, "Ubik.", "Dick, Philip K.", 0.7)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    assert await _recommended(session, user_id) == [nemesis, azazel, ubik]


async def test_authors_with_their_places_taken_do_not_leave_the_list_short(
    session: AsyncSession,
) -> None:
    """2027-01-01: the nearest records were all by two authors, and the list had 4 books."""
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    expected = []
    for block, author in enumerate(("Asimov, Isaac (1920-1992)", "Autor%_, Él", "")):
        for n in range(15):
            titn = 2 + block * 15 + n
            book = await _book(session, titn, f"Obra {titn}.", author, 0.95 - titn / 200)
            if n < 2:
                expected.append(book)
    last = await _book(session, 90, "Ubik.", "Dick, Philip K.", 0.5)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    assert await _recommended(session, user_id, limit=7) == [*expected, last]


async def test_a_candidate_carries_what_the_shelf_has_by_its_author(
    session: AsyncSession,
) -> None:
    anchor = await _book(session, 1, "El anclado.", "Autora, Una", 1.0)
    await _book(session, 2, "Fundación / Isaac Asimov.", "Asimov, Isaac (1920-1992)", 0.9)
    await _book(session, 3, "Ubik.", "Dick, Philip K.", 0.8)
    user_id = await _seed_reader_with_shelf(session, [UUID(anchor)])
    await _shelve_unmatched(session, user_id, "Foundation (Foundation, #1)", "Isaac Asimov")
    batch = await PostgresCandidateRetriever(session).retrieve(user_id, limit=10)
    assert [c.shelf_by_author for c in batch.candidates] == [("Foundation (Foundation, #1)",), ()]
