"""The cover of a record comes from its own ISBN, not from its collection's.

2027-01-01: «Némesis», «Azazel» and «Fundación» showed the cover of «Fundación e
Imperio». Their records list two ISBNs, and the first is the whole collection's.
"""

# ruff: noqa: F811 — the fixtures are imported from another integration module.

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select, text

from bibliohack.catalog.infrastructure.absysnet.parser import ParsedRecord
from bibliohack.catalog.infrastructure.postgres.catalog_ingest_repository import (
    PostgresCatalogIngestRepository,
)
from bibliohack.catalog.infrastructure.postgres.catalog_read_repository import (
    PostgresCatalogReadRepository,
)
from bibliohack.catalog.infrastructure.postgres.models import BibliographicRecordModel
from bibliohack.covers.domain.cover import Cover, CoverStatus
from bibliohack.covers.infrastructure.postgres.cover_repository import PostgresCoverRepository
from tests.recommendations.test_recommendations_integration import (
    applied_db,  # noqa: F401
    postgres_container,  # noqa: F401
    session,  # noqa: F401
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = pytest.mark.integration

COLLECTION, NEMESIS, AZAZEL = "9788401491368", "9788401496691", "9788401496684"


async def _record(session: AsyncSession, titn: int, title: str, *isbns: str) -> None:
    await PostgresCatalogIngestRepository(session).persist_parsed_record(
        parsed=ParsedRecord(titn=titn, title=title, isbns=isbns),
        copies=[],
        source_url=f"https://example.test/?TITN={titn}",
        source_hash=bytes([titn]) * 32,
    )


async def _cover(session: AsyncSession, isbn: str, sha256: str | None) -> None:
    status = CoverStatus.RESOLVED if sha256 else CoverStatus.NOFOUND
    await PostgresCoverRepository(session).upsert(Cover(isbn_13=isbn, status=status, sha256=sha256))


async def _cover_url(session: AsyncSession, titn: int) -> str | None:
    record_id = (
        await session.execute(
            select(BibliographicRecordModel.id).where(BibliographicRecordModel.titn == titn)
        )
    ).scalar_one()
    summaries = await PostgresCatalogReadRepository(session).summaries_by_record_ids([record_id])
    cover = summaries[record_id].cover
    return cover.url if cover is not None else None


async def test_the_cover_of_the_collection_is_not_the_cover_of_a_volume(
    session: AsyncSession,
) -> None:
    await _record(session, 1, "Némesis / Isaac Asimov.", COLLECTION, NEMESIS)
    await _record(session, 2, "Azazel / Isaac Asimov.", COLLECTION, AZAZEL)
    await _cover(session, COLLECTION, "c" * 64)
    await _cover(session, NEMESIS, "a" * 64)
    await _cover(session, AZAZEL, None)

    assert await _cover_url(session, 1) == f"/catalog/covers/{'a' * 64}.webp"
    assert await _cover_url(session, 2) is None  # none of its own: the web draws one


async def test_an_isbn_shared_by_records_of_one_book_keeps_its_cover(
    session: AsyncSession,
) -> None:
    await _record(session, 1, "Némesis / Isaac Asimov.", COLLECTION, NEMESIS)
    await _record(session, 2, "Némesis [Texto impreso] / Isaac Asimov.", COLLECTION)
    await _cover(session, COLLECTION, "c" * 64)
    await _cover(session, NEMESIS, None)

    assert await _cover_url(session, 1) == f"/catalog/covers/{'c' * 64}.webp"


async def test_who_else_has_an_isbn_is_answered_by_an_index(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL enable_seqscan = off"))
    await session.execute(text("SET LOCAL enable_bitmapscan = off"))
    plan = await session.execute(
        text("EXPLAIN SELECT record_id FROM isbns WHERE isbn = '9788401491368'")
    )
    assert "Index Only Scan using ix_isbns_isbn_record" in "\n".join(plan.scalars())


def test_the_index_is_left_to_the_online_phase() -> None:
    path = next((Path(__file__).resolve().parents[2] / "alembic/versions").glob("*_0031_*.py"))
    spec = importlib.util.spec_from_file_location("m0031", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.ONLINE is True
