"""Postgres-backed `CatalogReadRepository` for the public API.

Uses SQLAlchemy 2.0 + the `spanish_unaccent` FTS configuration we seeded
in the migration. Search ranks by `ts_rank_cd` so the most relevant
results come first.

Returns DTOs from `catalog/application/dto.py`, not ORM models — the HTTP
layer maps DTOs to Pydantic schemas without ever importing SQLAlchemy.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import Double, Select, String, column, func, select, text, true, tuple_, values
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import selectinload

from bibliohack.availability.domain.status import AvailabilityStatus
from bibliohack.availability.infrastructure.postgres.models import (
    AvailabilitySnapshotModel,
    CopyLatestStatusModel,
)
from bibliohack.catalog.application.dto import (
    AuthorCount,
    BrowsePage,
    CatalogRecordSummary,
    CatalogRecordView,
    CopyView,
    CoverView,
    FacetCount,
    RankedRecord,
    SearchPage,
)
from bibliohack.catalog.domain.facet_cube import FACET_DIMENSIONS, CubeScope, FacetSelection
from bibliohack.catalog.domain.literary_profile import (
    SearchScope,
    default_scope_audiences,
    default_scope_forms,
)
from bibliohack.catalog.domain.work import Work
from bibliohack.catalog.infrastructure.postgres.facet_cube_source import load_facet_cube
from bibliohack.catalog.infrastructure.postgres.knn_sql import (
    KNN_EF_SEARCH,
    cosine_distance_to,
    prepare_index_walk,
)
from bibliohack.catalog.infrastructure.postgres.models import (
    BibliographicRecordModel,
    ContributorModel,
    IsbnModel,
    RecordRelevanceModel,
)
from bibliohack.catalog.infrastructure.postgres.scope_sql import (
    BLOCKING_STATUSES,
    conditions_for,
    copy_is_optimistically_available,
    held_in,
)
from bibliohack.catalog.infrastructure.postgres.semantic_page import (
    neighbours_to_ask,
    rows_deciding_page,
    tie_crosses_the_cut,
)
from bibliohack.covers.infrastructure.postgres.models import CoverModel
from bibliohack.holdings.infrastructure.postgres.models import BranchModel, CopyModel

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy import Row
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from bibliohack.catalog.application.ports import FacetCubeSource, ScopedFacetCubes
    from bibliohack.catalog.domain.facet_cube import FacetCube
    from bibliohack.catalog.domain.titn import Titn

# Hard upper bound on `limit` so a pathological caller can't request a
# million rows in one go.
_MAX_SEARCH_LIMIT = 100

# How far a semantic search pages: ten pages of 20. Each page asks the index
# only for the neighbours it needs (semantic_page.py).
_KNN_POOL = 200

# Served, content-addressed cover URL (under /catalog so it rides the existing
# tunnel route to the api). Immutable, so it's safe to cache hard at the edge.
_COVER_URL = "/catalog/covers/{}.webp"
# CoverModel.status value that means the image is in the store (kept as a
# literal here to avoid importing the covers domain enum into this read model).
_COVER_RESOLVED = "resolved"
# Records read to tell if an ISBN is a collection's. Each can be a disk read.
_ISBN_HOLDERS = 4


_SelectT = TypeVar("_SelectT", bound=Select)  # type: ignore[type-arg]


class PostgresCatalogReadRepository:
    """Concrete `CatalogReadRepository` backed by SQLAlchemy."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        primary_branch_code: str | None = None,
        catalogue_facets: FacetCubeSource | None = None,
        scoped_facets: ScopedFacetCubes | None = None,
        knn_pool: int = _KNN_POOL,
        knn_ef_search: int = KNN_EF_SEARCH,
    ) -> None:
        self._session = session
        # The whole catalogue's facet cube (cached by the caller). Without it,
        # even an unfiltered browse builds its cube live.
        self._catalogue_facets = catalogue_facets
        # The cubes of the reader's libraries and of what is on the shelf now
        # (cached by the caller). Without them those browses count live.
        self._scoped_facets = scoped_facets
        # How many nearest neighbours semantic search pages through, and how many
        # candidates the index walk weighs to find them.
        self._knn_pool = knn_pool
        self._knn_ef_search = knn_ef_search
        # The signed-in reader's primary branch (their first followed branch),
        # resolved by the router independently of `library_scope`. Drives
        # `available_at_primary` on summaries and the "available at my library"
        # meaning of the browse `available_only` filter. None for anon/no-follow.
        self._primary_branch_code = primary_branch_code

    async def find_by_titn(self, titn: Titn) -> CatalogRecordView | None:
        stmt = (
            select(BibliographicRecordModel)
            .where(BibliographicRecordModel.titn == int(titn))
            .options(
                selectinload(BibliographicRecordModel.contributors),
                selectinload(BibliographicRecordModel.subjects),
                selectinload(BibliographicRecordModel.isbns),
            )
        )
        record = (await self._session.execute(stmt)).scalar_one_or_none()
        if record is None:
            return None

        # Fetch copies + branches in one go.
        copies_stmt = (
            select(CopyModel, BranchModel.name)
            .join(BranchModel, BranchModel.code == CopyModel.branch_code)
            .where(CopyModel.record_id == record.id)
            .order_by(BranchModel.name.asc())
        )
        copies_rows = (await self._session.execute(copies_stmt)).all()

        # Enrich each copy with its latest availability snapshot.
        status_by_copy = await self._latest_status_by_copy([copy.id for copy, _ in copies_rows])
        unknown = (AvailabilityStatus.UNKNOWN.value, None)
        copy_views: list[CopyView] = []
        for copy, branch_name in copies_rows:
            status, due_back_at = status_by_copy.get(copy.id, unknown)
            copy_views.append(
                CopyView(
                    branch_code=copy.branch_code,
                    branch_name=branch_name,
                    signature=copy.signature,
                    status=status,
                    due_back_at=due_back_at,
                )
            )

        covers = await self._covers_by_record([record.id])

        return CatalogRecordView(
            titn=record.titn,
            title=record.title,
            subtitle=record.subtitle,
            document_type=record.document_type,
            language=record.language,
            pub_year=record.pub_year,
            publisher=record.publisher,
            classification=record.classification,
            audience=record.audience,
            literary_form=record.literary_form,
            genre=record.genre,
            authors=tuple(c.name for c in record.contributors if c.role == "author"),
            subjects=tuple(s.subject for s in record.subjects),
            isbns=tuple(i.isbn for i in record.isbns),
            copies=tuple(copy_views),
            source_url=record.source_url,
            cover=covers.get(record.id),
        )

    async def _latest_status_by_copy(
        self, copy_ids: list[object]
    ) -> dict[object, tuple[str, str | None]]:
        """Latest (status, due_back_at) per copy, from `copy_latest_status`.

        The due date is only in the snapshot series, so it is fetched for the
        copies out of circulation alone, by their exact (copy, moment) key.
        Returns ISO date strings so the application/HTTP layers stay free of
        `date`.
        """
        if not copy_ids:
            return {}
        latest = (
            await self._session.execute(
                select(
                    CopyLatestStatusModel.copy_id,
                    CopyLatestStatusModel.status,
                    CopyLatestStatusModel.observed_at,
                ).where(CopyLatestStatusModel.copy_id.in_(copy_ids))
            )
        ).all()
        due = await self._due_dates(
            [(row.copy_id, row.observed_at) for row in latest if row.status in BLOCKING_STATUSES]
        )
        return {row.copy_id: (row.status, due.get(row.copy_id)) for row in latest}

    async def _due_dates(self, observations: list[tuple[UUID, datetime]]) -> dict[object, str]:
        """Due date of each (copy, moment) observation that recorded one."""
        if not observations:
            return {}
        moments = [observed_at for _, observed_at in observations]
        stmt = select(
            AvailabilitySnapshotModel.copy_id, AvailabilitySnapshotModel.due_back_at
        ).where(
            tuple_(AvailabilitySnapshotModel.copy_id, AvailabilitySnapshotModel.observed_at).in_(
                observations
            ),
            # Redundant, but it is what lets TimescaleDB skip the other chunks.
            AvailabilitySnapshotModel.observed_at.between(min(moments), max(moments)),
            AvailabilitySnapshotModel.due_back_at.is_not(None),
        )
        return {
            copy_id: due_back_at.isoformat()
            for copy_id, due_back_at in (await self._session.execute(stmt)).all()
            if due_back_at is not None
        }

    async def _relevance_by_record(self, record_ids: Sequence[object]) -> dict[object, float]:
        """Precomputed relevance per record (migration 0024 moved it off the row)."""
        stmt = select(RecordRelevanceModel.record_id, RecordRelevanceModel.score).where(
            RecordRelevanceModel.record_id.in_(record_ids)
        )
        return {rid: float(score) for rid, score in (await self._session.execute(stmt)).all()}

    async def _covers_by_record(self, record_ids: Sequence[object]) -> dict[object, CoverView]:
        """One CoverView per record, joined via ISBN (records → isbns → covers).

        A record of a collection lists two ISBNs, its own and the collection's,
        and the cover of the second is that of some other volume: it is left out.
        Of the rest, a `resolved` cover goes first. The status/source are returned
        even when not resolved, so the frontend can show the right placeholder
        state rather than nothing.
        """
        if not record_ids:
            return {}
        stmt = (
            select(
                IsbnModel.record_id,
                IsbnModel.isbn,
                BibliographicRecordModel.title,
                CoverModel.status,
                CoverModel.source,
                CoverModel.sha256,
            )
            .join(BibliographicRecordModel, BibliographicRecordModel.id == IsbnModel.record_id)
            .outerjoin(CoverModel, CoverModel.isbn_13 == IsbnModel.isbn)
            .where(IsbnModel.record_id.in_(record_ids))
            .order_by(
                IsbnModel.record_id,
                (CoverModel.status == _COVER_RESOLVED).desc().nullslast(),
                IsbnModel.isbn,
            )
        )
        rows = (await self._session.execute(stmt)).all()
        isbns_of = Counter(row.record_id for row in rows)
        titles = await self._titles_sharing(
            {r.isbn for r in rows if isbns_of[r.record_id] > 1 and r.status == _COVER_RESOLVED}
        )
        out: dict[object, CoverView] = {}
        for row in rows:
            if row.record_id in out or row.status is None:
                continue
            if titles.get(row.isbn, set()) - {Work.of(row.title).title}:
                continue  # the collection's
            resolved = row.status == _COVER_RESOLVED and row.sha256
            out[row.record_id] = CoverView(
                status=row.status,
                source=row.source,
                url=_COVER_URL.format(row.sha256) if resolved else None,
            )
        return out

    async def _titles_sharing(self, isbns: set[str]) -> dict[str, set[str]]:
        """The titles, as `Work` reads them, of a few of the records with each ISBN."""
        if not isbns:
            return {}
        asked = values(column("isbn", String), name="asked").data([(i,) for i in sorted(isbns)])
        holders = (
            select(IsbnModel.record_id)
            .where(IsbnModel.isbn == asked.c.isbn)
            .order_by(IsbnModel.record_id)
            .limit(_ISBN_HOLDERS)
            .lateral("holders")
        )
        stmt = (
            select(asked.c.isbn, BibliographicRecordModel.title)
            .select_from(asked)
            .join(holders, true())
            .join(BibliographicRecordModel, BibliographicRecordModel.id == holders.c.record_id)
        )
        titles: dict[str, set[str]] = {}
        for isbn, title in (await self._session.execute(stmt)).all():
            titles.setdefault(isbn, set()).add(Work.of(title).title)
        return titles

    async def search(
        self,
        *,
        query: str,
        limit: int = 20,
        offset: int = 0,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> SearchPage:
        cleaned = query.strip()
        if not cleaned:
            return SearchPage(query=query, items=(), total=0, limit=limit, offset=offset)

        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        capped_offset = max(0, offset)

        base_q = self._matching(
            select(BibliographicRecordModel), cleaned, scope, library_branch_codes
        )

        # Count first (separate query — keeps the main fetch indexable).
        total = (
            await self._session.execute(select(func.count()).select_from(base_q.subquery()))
        ).scalar_one()

        page_stmt = (
            _by_text_rank(base_q, cleaned)
            .options(selectinload(BibliographicRecordModel.contributors))
            .limit(capped_limit)
            .offset(capped_offset)
        )
        rows = (await self._session.execute(page_stmt)).scalars().all()

        items = await self._summarize(rows)

        return SearchPage(
            query=query,
            items=items,
            total=int(total),
            limit=capped_limit,
            offset=capped_offset,
        )

    async def keyword_ranking(
        self,
        *,
        query: str,
        limit: int,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> tuple[RankedRecord, ...]:
        """The first `limit` records of `search`, without reading their data."""
        cleaned = query.strip()
        if not cleaned:
            return ()
        matching = self._matching(_ranked_columns(), cleaned, scope, library_branch_codes)
        stmt = _by_text_rank(matching, cleaned).limit(max(1, min(limit, _MAX_SEARCH_LIMIT)))
        return _ranked(await self._session.execute(stmt))

    def _matching(
        self, stmt: _SelectT, query: str, scope: SearchScope, branch_codes: list[str] | None
    ) -> _SelectT:
        """Keep the records whose text matches `query`, within both scopes."""
        matches = BibliographicRecordModel.fts.op("@@")(_tsquery(query))
        return self._apply_library_scope(
            self._apply_scope(stmt.where(matches), scope), branch_codes
        )

    async def browse(
        self,
        *,
        author: str | None = None,
        language: str | None = None,
        genre: str | None = None,
        audience: str | None = None,
        literary_form: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        available_only: bool = False,
        sort: str = "newest",
        limit: int = 20,
        offset: int = 0,
        library_branch_codes: list[str] | None = None,
    ) -> BrowsePage:
        """Faceted catalogue navigator (no query string — filters + facets).

        Unlike search, browse covers the WHOLE mirror by default: the facets
        (genre / language / audience / literary_form) give the user the
        scoping levers explicitly, and the counts double as a view of how far
        the crawl has got. Facet counts follow the standard faceted-navigation
        contract: each dimension's counts are computed with every active
        filter EXCEPT its own, so selecting a value never zeroes its siblings.
        """
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        capped_offset = max(0, offset)

        selection = FacetSelection(
            genre=genre, language=language, audience=audience, literary_form=literary_form
        )
        # Filters the cube has no dimension for. They narrow the set every count
        # is taken over, so no facet excludes them. The reader's libraries and
        # «solo disponibles» form a `CubeScope`, whose cube can be cached;
        # author and year narrow live.
        scope = CubeScope.of(
            library_branch_codes=library_branch_codes,
            available_only=available_only,
            # D-I: with a primary branch «disponible» means "at MY library";
            # anon/no-follow keeps the network-wide meaning.
            available_at=self._primary_branch_code if available_only else None,
        )
        narrowing = self._narrowing(author=author, year_from=year_from, year_to=year_to)
        base_q = select(BibliographicRecordModel).where(
            *narrowing, *conditions_for(scope), *_selected(selection)
        )

        order: tuple[ColumnElement[Any], ...]
        page_q = base_q
        if sort == "title":
            order = (BibliographicRecordModel.title.asc(), BibliographicRecordModel.titn.asc())
        elif sort == "newest":
            order = (
                BibliographicRecordModel.pub_year.desc().nulls_last(),
                BibliographicRecordModel.titn.desc(),
            )
        else:  # "relevance" (default) — precomputed score, titn as stable tiebreak
            # INNER JOIN (every record has a trigger-seeded row) so Postgres can
            # walk ix_record_relevance_score instead of sorting the catalogue.
            page_q = _join_relevance(base_q)
            order = (
                RecordRelevanceModel.score.desc(),
                BibliographicRecordModel.titn.desc(),
            )
        page_stmt = (
            page_q.options(selectinload(BibliographicRecordModel.contributors))
            .order_by(*order)
            .limit(capped_limit)
            .offset(capped_offset)
        )
        rows = (await self._session.execute(page_stmt)).scalars().all()
        items = await self._summarize(rows)

        cube = await self._facet_cube(scope, narrowing)
        return BrowsePage(
            items=items,
            total=cube.total(selection),
            limit=capped_limit,
            offset=capped_offset,
            facets={
                dim: tuple(
                    FacetCount(value=c.value, count=c.records) for c in cube.counts(dim, selection)
                )
                for dim in FACET_DIMENSIONS
            },
        )

    async def _facet_cube(
        self, scope: CubeScope, narrowing: Sequence[ColumnElement[bool]]
    ) -> FacetCube:
        """The cube the browse counts come from.

        Without author/year narrowing it is a cached one: the whole catalogue's
        for the front-door /browse, which then runs no aggregate at all, or the
        scope's (the reader's libraries, what is on the shelf now). Narrowed, it
        is built for that set in one GROUP BY.
        """
        if not narrowing:
            if scope.is_whole_catalogue and self._catalogue_facets is not None:
                return await self._catalogue_facets.load()
            if not scope.is_whole_catalogue and self._scoped_facets is not None:
                return await self._scoped_facets.load(scope)
        return await load_facet_cube(self._session, [*narrowing, *conditions_for(scope)])

    def _narrowing(
        self,
        *,
        author: str | None,
        year_from: int | None,
        year_to: int | None,
    ) -> list[ColumnElement[bool]]:
        conditions: list[ColumnElement[bool]] = []
        if author is not None:
            conditions.append(
                select(ContributorModel.record_id)
                .where(
                    ContributorModel.record_id == BibliographicRecordModel.id,
                    ContributorModel.role == "author",
                    ContributorModel.name == author,
                )
                .exists()
            )
        if year_from is not None:
            conditions.append(BibliographicRecordModel.pub_year >= year_from)
        if year_to is not None:
            conditions.append(BibliographicRecordModel.pub_year <= year_to)
        return conditions

    async def authors(
        self, *, query: str | None = None, limit: int = 30
    ) -> tuple[AuthorCount, ...]:
        """Author directory: distinct contributor names with record counts.

        With `query`, filters by case-insensitive substring (served by the
        existing trigram index on contributor names); without it, returns the
        most-represented authors in the mirror.
        """
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        records = func.count(func.distinct(ContributorModel.record_id))
        stmt = (
            select(ContributorModel.name, records)
            .where(ContributorModel.role == "author")
            .group_by(ContributorModel.name)
            .order_by(records.desc(), ContributorModel.name.asc())
            .limit(capped_limit)
        )
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            stmt = stmt.where(ContributorModel.name.ilike(f"%{escaped}%", escape="\\"))
        return tuple(
            AuthorCount(name=name, records=int(n))
            for name, n in (await self._session.execute(stmt)).all()
        )

    async def semantic_search(
        self,
        *,
        query_vector: Sequence[float],
        query: str = "",
        limit: int = 20,
        offset: int = 0,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> SearchPage:
        """K-nearest-neighbour search over BGE-M3 embeddings (pgvector cosine).

        Ranks records by cosine distance to `query_vector` (the caller embeds
        the user's query with the same model). Only records that already have
        an embedding participate. `scope` applies the same literary/non-fiction
        filter as FTS.

        The neighbours come from a walk of the HNSW index, whose ORDER BY must
        be the distance and nothing else; the D16 tie-break (relevance, then
        titn) is applied outside. A page asks only for the neighbours it needs
        (`semantic_page.py`), and pagination stops at `knn_pool`.

        `total` is the pool's size while there are more rows than the page
        shows, and the number found once the walk runs out: a nearest-neighbour
        query has no "matching" set to count, and counting the embedded
        catalogue was a full scan that grew with the backfill (15 s on
        2026-11-26).
        """
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        capped_offset = max(0, offset)

        vector = list(query_vector)
        if not vector:
            return SearchPage(
                query=query, items=(), total=0, limit=capped_limit, offset=capped_offset
            )
        if capped_offset >= self._knn_pool:
            return SearchPage(
                query=query,
                items=(),
                total=self._knn_pool,
                limit=capped_limit,
                offset=capped_offset,
            )

        deciding, page_offset, total = await self._nearest_for_page(
            vector,
            limit=capped_limit,
            offset=capped_offset,
            scope=scope,
            library_branch_codes=library_branch_codes,
        )
        if not deciding:
            return SearchPage(
                query=query, items=(), total=total, limit=capped_limit, offset=capped_offset
            )
        page_stmt = (
            _by_distance(select(BibliographicRecordModel), deciding)
            .options(selectinload(BibliographicRecordModel.contributors))
            .limit(capped_limit)
            .offset(page_offset)
        )
        rows = (await self._session.execute(page_stmt)).scalars().all()

        items = await self._summarize(rows)
        return SearchPage(
            query=query,
            items=items,
            total=total,
            limit=capped_limit,
            offset=capped_offset,
        )

    async def semantic_ranking(
        self,
        *,
        query_vector: Sequence[float],
        limit: int,
        scope: SearchScope = SearchScope.LITERARY,
        library_branch_codes: list[str] | None = None,
    ) -> tuple[RankedRecord, ...]:
        """The first `limit` records of `semantic_search`, without reading their data."""
        vector = list(query_vector)
        if not vector:
            return ()
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        deciding, _, _ = await self._nearest_for_page(
            vector,
            limit=capped_limit,
            offset=0,
            scope=scope,
            library_branch_codes=library_branch_codes,
        )
        if not deciding:
            return ()
        stmt = _by_distance(_ranked_columns(), deciding).limit(capped_limit)
        return _ranked(await self._session.execute(stmt))

    async def _nearest_for_page(
        self,
        vector: list[float],
        *,
        limit: int,
        offset: int,
        scope: SearchScope,
        library_branch_codes: list[str] | None,
    ) -> tuple[list[tuple[UUID, float]], int, int]:
        """The (id, distance) pairs that decide a page, the page's offset within
        them, and the search's total."""
        distance = cosine_distance_to(vector)
        nearest_q = select(BibliographicRecordModel.id, distance.label("distance")).where(
            BibliographicRecordModel.embedding.is_not(None)
        )
        nearest_q = self._apply_library_scope(
            self._apply_scope(nearest_q, scope), library_branch_codes
        )
        await prepare_index_walk(self._session, ef_search=self._knn_ef_search)

        # The (id, distance) pairs come back to the process, which hands the
        # rows that can appear in this page to the page query as a VALUES list.
        asked = neighbours_to_ask(offset=offset, limit=limit, pool=self._knn_pool)
        while True:
            nearest_rows = [
                (row.id, float(row.distance))
                for row in await self._session.execute(
                    nearest_q.order_by(distance.asc()).limit(asked)
                )
            ]
            if asked == self._knn_pool or not tie_crosses_the_cut(
                nearest_rows, offset=offset, limit=limit, asked=asked
            ):
                break
            asked = min(self._knn_pool, asked * 2)
        total = len(nearest_rows) if len(nearest_rows) < asked else self._knn_pool
        deciding, page_offset = rows_deciding_page(nearest_rows, offset=offset, limit=limit)
        return deciding, page_offset, total

    async def similar_to(
        self,
        titn: Titn,
        *,
        limit: int = 8,
        scope: SearchScope = SearchScope.LITERARY,
    ) -> tuple[CatalogRecordSummary, ...]:
        """Records nearest to `titn` in embedding space ("más como este").

        Uses the record's *stored* vector (no model call needed), so this is a
        pure pgvector KNN. Excludes the record itself. Returns an empty tuple
        when the record is unknown or not yet embedded.
        """
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))

        anchor = (
            await self._session.execute(
                select(BibliographicRecordModel.id, BibliographicRecordModel.embedding).where(
                    BibliographicRecordModel.titn == int(titn)
                )
            )
        ).first()
        if anchor is None or anchor.embedding is None:
            return ()

        distance = cosine_distance_to(anchor.embedding)
        # The KNN ORDER BY must be the distance and NOTHING else: that is the
        # only shape pgvector can serve from the HNSW index. Until 2026-10-23
        # this also ordered by titn, which forced a parallel seq scan + sort of
        # the whole table (~4.6 s median in production, 1.7M rows). The titn
        # tie-break survives in the outer query, over at most `limit` rows.
        nearest_q = select(BibliographicRecordModel.id, distance.label("distance")).where(
            BibliographicRecordModel.embedding.is_not(None),
            BibliographicRecordModel.id != anchor.id,
        )
        nearest = (
            self._apply_scope(nearest_q, scope)
            .order_by(distance.asc())
            .limit(capped_limit)
            .subquery("nearest")
        )
        # An HNSW walk filters AFTER collecting `hnsw.ef_search` (40) candidates,
        # so when the scope hides the nearest ones the strip comes back short
        # (5 of 8 for one anchor in production). The iterative scan keeps
        # walking until the LIMIT is met; `relaxed_order` may hand rows back
        # slightly out of order, which the outer ORDER BY puts right.
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))
        stmt = (
            select(BibliographicRecordModel)
            .join(nearest, nearest.c.id == BibliographicRecordModel.id)
            .options(selectinload(BibliographicRecordModel.contributors))
            .order_by(nearest.c.distance.asc(), BibliographicRecordModel.titn.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return await self._summarize(rows)

    async def summaries_by_record_ids(
        self, record_ids: Sequence[object]
    ) -> dict[object, CatalogRecordSummary]:
        """Map record id → enriched summary (cover + availability + copies).

        A cross-context read helper: other contexts (e.g. the reading-history
        shelf) hold catalogue record ids and need the same display projection
        search uses, without duplicating the cover/availability joins. Keyed by
        record id for easy join-back on the caller's side.
        """
        ids = list(record_ids)
        if not ids:
            return {}
        stmt = (
            select(BibliographicRecordModel)
            .where(BibliographicRecordModel.id.in_(ids))
            .options(selectinload(BibliographicRecordModel.contributors))
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        summaries = await self._summarize(rows)
        return {row.id: summary for row, summary in zip(rows, summaries, strict=True)}

    @staticmethod
    def _apply_scope(stmt: _SelectT, scope: SearchScope) -> _SelectT:
        """Apply the default literary/non-fiction visibility filter.

        Shared by FTS + semantic search so both honour the same `scope`
        semantics: LITERARY hides confidently children's/youth or non-fiction
        records; ALL skips the filter.
        """
        if scope is SearchScope.LITERARY:
            return stmt.where(
                BibliographicRecordModel.audience.in_(default_scope_audiences()),
                BibliographicRecordModel.literary_form.in_(default_scope_forms()),
            )
        return stmt

    @staticmethod
    def _apply_library_scope(stmt: _SelectT, branch_codes: list[str] | None) -> _SelectT:
        """Hard-filter to records held in a set of branches (Libraries L3)."""
        condition = _library_scope_condition(branch_codes)
        return stmt if condition is None else stmt.where(condition)

    async def _summarize(
        self, rows: Sequence[BibliographicRecordModel]
    ) -> tuple[CatalogRecordSummary, ...]:
        """Enrich a page of records into summaries (copies + availability + cover).

        Shared by FTS search, semantic search, and "more like this" so the
        per-row copies-count, available-now count, and cover join are written
        once. Preserves the input row order (the caller's relevance order).
        """
        ids = [r.id for r in rows]
        if not ids:
            return ()

        # Copies count per record (one extra round-trip; acceptable for
        # pages of up to ~100 rows).
        counts_stmt = (
            select(CopyModel.record_id, func.count(CopyModel.id))
            .where(CopyModel.record_id.in_(ids))
            .group_by(CopyModel.record_id)
        )
        copies_count_by_id = {
            rid: int(n) for rid, n in (await self._session.execute(counts_stmt)).all()
        }

        # Optimistically-available copies per record (D-G). We pull
        # (record_id, branch_code) per available copy so one pass yields both
        # the copy count and the distinct available-branch set.
        avail_stmt = select(CopyModel.record_id, CopyModel.branch_code).where(
            CopyModel.record_id.in_(ids),
            CopyModel.is_active.is_(True),
            copy_is_optimistically_available(),
        )
        available_count_by_id: dict[object, int] = {}
        available_branches_by_id: dict[object, set[str]] = {}
        for rid, branch_code in (await self._session.execute(avail_stmt)).all():
            available_count_by_id[rid] = available_count_by_id.get(rid, 0) + 1
            available_branches_by_id.setdefault(rid, set()).add(branch_code)

        covers_by_id = await self._covers_by_record(ids)
        score_by_id = await self._relevance_by_record(ids)

        primary = self._primary_branch_code
        summaries: list[CatalogRecordSummary] = []
        for r in rows:
            branches = available_branches_by_id.get(r.id, set())
            summaries.append(
                CatalogRecordSummary(
                    titn=r.titn,
                    title=r.title,
                    authors=tuple(c.name for c in r.contributors if c.role == "author"),
                    publisher=r.publisher,
                    pub_year=r.pub_year,
                    copies_count=copies_count_by_id.get(r.id, 0),
                    audience=r.audience,
                    literary_form=r.literary_form,
                    genre=r.genre,
                    available_count=available_count_by_id.get(r.id, 0),
                    available_branch_codes=tuple(sorted(branches)),
                    available_at_primary=(primary in branches) if primary is not None else None,
                    cover=covers_by_id.get(r.id),
                    relevance_score=score_by_id.get(r.id, 0.0),
                )
            )
        return tuple(summaries)


def _tsquery(query: str) -> ColumnElement[Any]:
    """`plainto_tsquery` takes the reader's text safely: it has no operators."""
    return func.plainto_tsquery("spanish_unaccent", query)


def _by_text_rank[S: Select[Any]](stmt: S, query: str) -> S:
    """D16: the text rank drives the order, and relevance only breaks its ties
    (ts_rank_cd gives many), so a stronger match is never displaced."""
    return _join_relevance(stmt).order_by(
        func.ts_rank_cd(BibliographicRecordModel.fts, _tsquery(query)).desc(),
        RecordRelevanceModel.score.desc(),
        BibliographicRecordModel.titn.asc(),
    )


def _by_distance[S: Select[Any]](stmt: S, neighbours: list[tuple[UUID, float]]) -> S:
    """D16: cosine distance drives the order; relevance only breaks ties."""
    nearest = (
        values(column("id", PG_UUID), column("distance", Double), name="nearest")
        .data(neighbours)
        .alias("nearest")
    )
    return _join_relevance(
        stmt.join(nearest, nearest.c.id == BibliographicRecordModel.id)
    ).order_by(
        nearest.c.distance.asc(),
        RecordRelevanceModel.score.desc(),
        BibliographicRecordModel.titn.asc(),
    )


def _ranked_columns() -> Select[Any]:
    return select(
        BibliographicRecordModel.id, BibliographicRecordModel.titn, RecordRelevanceModel.score
    ).select_from(BibliographicRecordModel)


def _ranked(rows: Iterable[Row[Any]]) -> tuple[RankedRecord, ...]:
    return tuple(
        RankedRecord(record_id=row.id, titn=row.titn, relevance_score=float(row.score))
        for row in rows
    )


def _join_relevance[S: Select[Any]](stmt: S) -> S:
    """INNER JOIN the record's precomputed relevance row (migration 0024).

    Inner, not outer: an AFTER INSERT trigger seeds a `record_relevance` row
    for every record, and only the inner join lets the planner drive the
    relevance-default /browse from `ix_record_relevance_score` (~40 ms on prod
    vs ~4.7 s for LEFT JOIN + COALESCE, which sorts the whole catalogue).
    """
    return stmt.join(
        RecordRelevanceModel,
        RecordRelevanceModel.record_id == BibliographicRecordModel.id,
    )


def _library_scope_condition(branch_codes: list[str] | None) -> ColumnElement[bool] | None:
    """Records held in one of `branch_codes`; ``None`` is the full catalogue.

    An empty list would match nothing, so callers pass ``None`` (not ``[]``)
    for "no scope".
    """
    return None if branch_codes is None else held_in(branch_codes)


def _selected(selection: FacetSelection) -> list[ColumnElement[bool]]:
    """Equality conditions for the facet values picked in `selection`."""
    return [
        getattr(BibliographicRecordModel, dim) == getattr(selection, dim)
        for dim in FACET_DIMENSIONS
        if getattr(selection, dim) is not None
    ]
