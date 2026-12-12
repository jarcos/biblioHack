"""Postgres-backed `CatalogReadRepository` for the public API.

Uses SQLAlchemy 2.0 + the `spanish_unaccent` FTS configuration we seeded
in the migration. Search ranks by `ts_rank_cd` so the most relevant
results come first.

Returns DTOs from `catalog/application/dto.py`, not ORM models — the HTTP
layer maps DTOs to Pydantic schemas without ever importing SQLAlchemy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from sqlalchemy import Select, func, select, text
from sqlalchemy.orm import selectinload

from bibliohack.availability.domain.status import AvailabilityStatus
from bibliohack.availability.infrastructure.postgres.models import AvailabilitySnapshotModel
from bibliohack.catalog.application.dto import (
    AuthorCount,
    BrowsePage,
    CatalogRecordSummary,
    CatalogRecordView,
    CopyView,
    CoverView,
    FacetCount,
    SearchPage,
)
from bibliohack.catalog.domain.facet_cube import FACET_DIMENSIONS, FacetSelection
from bibliohack.catalog.domain.literary_profile import (
    SearchScope,
    default_scope_audiences,
    default_scope_forms,
)
from bibliohack.catalog.infrastructure.postgres.facet_cube_source import load_facet_cube
from bibliohack.catalog.infrastructure.postgres.models import (
    BibliographicRecordModel,
    ContributorModel,
    IsbnModel,
    RecordRelevanceModel,
)
from bibliohack.covers.infrastructure.postgres.models import CoverModel
from bibliohack.holdings.infrastructure.postgres.models import BranchModel, CopyModel

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.sql.elements import ColumnElement

    from bibliohack.catalog.application.ports import FacetCubeSource
    from bibliohack.catalog.domain.facet_cube import FacetCube
    from bibliohack.catalog.domain.titn import Titn

# Hard upper bound on `limit` so a pathological caller can't request a
# million rows in one go.
_MAX_SEARCH_LIMIT = 100

# Nearest neighbours a semantic search ranks and pages through: ten pages of
# 20, and twice the most any caller asks for in one page (hybrid takes 50).
_KNN_POOL = 200

# Served, content-addressed cover URL (under /catalog so it rides the existing
# tunnel route to the api). Immutable, so it's safe to cache hard at the edge.
_COVER_URL = "/catalog/covers/{}.webp"
# CoverModel.status value that means the image is in the store (kept as a
# literal here to avoid importing the covers domain enum into this read model).
_COVER_RESOLVED = "resolved"

# A copy is "optimistically available" (D-G) unless its latest snapshot says it
# is out of circulation: loaned, reserved, or otherwise unavailable. Unknown and
# never-observed copies count as available — partial crawl coverage shouldn't
# make every card look empty. NOT IN this set ⇒ available.
_BLOCKING_STATUSES = (
    AvailabilityStatus.LOANED.value,
    AvailabilityStatus.RESERVED.value,
    AvailabilityStatus.UNAVAILABLE.value,
)

_SelectT = TypeVar("_SelectT", bound=Select)  # type: ignore[type-arg]


class PostgresCatalogReadRepository:
    """Concrete `CatalogReadRepository` backed by SQLAlchemy."""

    def __init__(
        self,
        session: AsyncSession,
        *,
        primary_branch_code: str | None = None,
        catalogue_facets: FacetCubeSource | None = None,
        knn_pool: int = _KNN_POOL,
    ) -> None:
        self._session = session
        # The whole catalogue's facet cube (cached by the caller). Without it,
        # even an unfiltered browse builds its cube live.
        self._catalogue_facets = catalogue_facets
        # How many nearest neighbours semantic search ranks and pages through.
        self._knn_pool = knn_pool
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
        """Latest (status, due_back_at) per copy via DISTINCT ON (copy_id).

        Reads the availability context's snapshot table directly — a read-model
        join, the same pragmatic shape as the holdings join above. Returns ISO
        date strings so the application/HTTP layers stay free of `date`.
        """
        if not copy_ids:
            return {}
        stmt = (
            select(
                AvailabilitySnapshotModel.copy_id,
                AvailabilitySnapshotModel.status,
                AvailabilitySnapshotModel.due_back_at,
            )
            .where(AvailabilitySnapshotModel.copy_id.in_(copy_ids))
            .distinct(AvailabilitySnapshotModel.copy_id)
            .order_by(
                AvailabilitySnapshotModel.copy_id,
                AvailabilitySnapshotModel.observed_at.desc(),
            )
        )
        out: dict[object, tuple[str, str | None]] = {}
        for copy_id, status, due in (await self._session.execute(stmt)).all():
            out[copy_id] = (status, due.isoformat() if due is not None else None)
        return out

    async def _relevance_by_record(self, record_ids: Sequence[object]) -> dict[object, float]:
        """Precomputed relevance per record (migration 0024 moved it off the row)."""
        stmt = select(RecordRelevanceModel.record_id, RecordRelevanceModel.score).where(
            RecordRelevanceModel.record_id.in_(record_ids)
        )
        return {rid: float(score) for rid, score in (await self._session.execute(stmt)).all()}

    async def _covers_by_record(self, record_ids: Sequence[object]) -> dict[object, CoverView]:
        """One CoverView per record, joined via ISBN (records → isbns → covers).

        Prefers a `resolved` cover when a record has several ISBNs; returns the
        status/source even when not resolved, so the frontend can show the
        right placeholder state rather than nothing.
        """
        if not record_ids:
            return {}
        stmt = (
            select(
                IsbnModel.record_id,
                CoverModel.status,
                CoverModel.source,
                CoverModel.sha256,
            )
            .join(CoverModel, CoverModel.isbn_13 == IsbnModel.isbn)
            .where(IsbnModel.record_id.in_(record_ids))
            .distinct(IsbnModel.record_id)
            .order_by(
                IsbnModel.record_id,
                (CoverModel.status == _COVER_RESOLVED).desc(),
                CoverModel.isbn_13,
            )
        )
        out: dict[object, CoverView] = {}
        for record_id, cstatus, source, sha256 in (await self._session.execute(stmt)).all():
            url = _COVER_URL.format(sha256) if cstatus == _COVER_RESOLVED and sha256 else None
            out[record_id] = CoverView(status=cstatus, source=source, url=url)
        return out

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

        # tsquery via plainto_tsquery — handles user input safely (no
        # operator injection) and uses our spanish_unaccent config.
        tsq = func.plainto_tsquery("spanish_unaccent", cleaned)
        rank = func.ts_rank_cd(BibliographicRecordModel.fts, tsq)

        base_q = select(BibliographicRecordModel).where(BibliographicRecordModel.fts.op("@@")(tsq))

        # Default ("literary") scope: adult literature, all genres. Hide only
        # records we are confident are children's/youth or non-fiction;
        # 'unknown' on either axis stays visible. SearchScope.ALL skips this.
        base_q = self._apply_scope(base_q, scope)
        # Library scope (L3): hard-filter to records held in followed branches.
        base_q = self._apply_library_scope(base_q, library_branch_codes)

        # Count first (separate query — keeps the main fetch indexable).
        total = (
            await self._session.execute(select(func.count()).select_from(base_q.subquery()))
        ).scalar_one()

        # D16: the query rank drives ordering; `relevance_score` only breaks
        # near-ties (ts_rank_cd produces many equal ranks), so a stronger
        # textual match is never displaced. titn is the final stable tiebreak.
        page_stmt = (
            _join_relevance(base_q)
            .options(selectinload(BibliographicRecordModel.contributors))
            .order_by(
                rank.desc(),
                RecordRelevanceModel.score.desc(),
                BibliographicRecordModel.titn.asc(),
            )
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
        # is taken over, so no facet excludes them.
        scope = self._browse_scope(
            author=author,
            year_from=year_from,
            year_to=year_to,
            available_only=available_only,
            library_branch_codes=library_branch_codes,
        )
        base_q = select(BibliographicRecordModel).where(*scope, *_selected(selection))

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

        cube = await self._facet_cube(scope)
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

    async def _facet_cube(self, scope: Sequence[ColumnElement[bool]]) -> FacetCube:
        """The cube the browse counts come from.

        Unscoped, it is the whole catalogue's, which the injected source keeps
        cached: the front-door /browse runs no aggregate at all. Scoped, it is
        built for that set in one GROUP BY — one pass instead of five.
        """
        if not scope and self._catalogue_facets is not None:
            return await self._catalogue_facets.load()
        return await load_facet_cube(self._session, scope)

    def _browse_scope(
        self,
        *,
        author: str | None,
        year_from: int | None,
        year_to: int | None,
        available_only: bool,
        library_branch_codes: list[str] | None,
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
        # Library scope (L3) — a hard pre-filter, not a facet.
        library = _library_scope_condition(library_branch_codes)
        if library is not None:
            conditions.append(library)
        if available_only:
            conditions.append(self._available_condition())
        return conditions

    def _available_condition(self) -> ColumnElement[bool]:
        """ "Solo disponibles ahora" (D-I): optimistic availability.

        When the reader has a primary branch it means "available at MY
        library"; anon/no-follow keeps the network-wide meaning. Server-side
        EXISTS so pagination stays exact (distance/radius never enter here;
        that's client-side).
        """
        latest = (
            select(
                AvailabilitySnapshotModel.copy_id.label("copy_id"),
                AvailabilitySnapshotModel.status.label("status"),
            )
            .distinct(AvailabilitySnapshotModel.copy_id)
            .order_by(
                AvailabilitySnapshotModel.copy_id,
                AvailabilitySnapshotModel.observed_at.desc(),
            )
            .subquery()
        )
        avail_exists = (
            select(CopyModel.id)
            .outerjoin(latest, latest.c.copy_id == CopyModel.id)
            .where(
                CopyModel.record_id == BibliographicRecordModel.id,
                CopyModel.is_active.is_(True),
                func.coalesce(latest.c.status, AvailabilityStatus.UNKNOWN.value).notin_(
                    _BLOCKING_STATUSES
                ),
            )
        )
        if self._primary_branch_code is not None:
            avail_exists = avail_exists.where(CopyModel.branch_code == self._primary_branch_code)
        return avail_exists.exists()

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

        The nearest `knn_pool` records come from a walk of the HNSW index,
        whose ORDER BY must be the distance and nothing else; the D16
        tie-break (relevance, then titn) is applied outside, over that pool.
        `total` is the pool's size, as in hybrid search: a nearest-neighbour
        query has no "matching" set to count, and counting the embedded
        catalogue was a full scan that grew with the backfill (15 s on
        2026-11-26). Pagination therefore stops at the pool.
        """
        capped_limit = max(1, min(limit, _MAX_SEARCH_LIMIT))
        capped_offset = max(0, offset)

        vector = list(query_vector)
        if not vector:
            return SearchPage(
                query=query, items=(), total=0, limit=capped_limit, offset=capped_offset
            )

        distance = BibliographicRecordModel.embedding.cosine_distance(vector)
        nearest_q = select(BibliographicRecordModel.id, distance.label("distance")).where(
            BibliographicRecordModel.embedding.is_not(None)
        )
        nearest_q = self._apply_library_scope(
            self._apply_scope(nearest_q, scope), library_branch_codes
        )
        nearest = nearest_q.order_by(distance.asc()).limit(self._knn_pool).subquery("nearest")
        # Scope filters apply after the walk has collected `hnsw.ef_search`
        # candidates; the iterative scan keeps walking until the pool is full.
        await self._session.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))

        total = (
            await self._session.execute(select(func.count()).select_from(nearest))
        ).scalar_one()

        # D16: cosine distance drives ordering; relevance only breaks ties.
        page_stmt = (
            _join_relevance(
                select(BibliographicRecordModel).join(
                    nearest, nearest.c.id == BibliographicRecordModel.id
                )
            )
            .options(selectinload(BibliographicRecordModel.contributors))
            .order_by(
                nearest.c.distance.asc(),
                RecordRelevanceModel.score.desc(),
                BibliographicRecordModel.titn.asc(),
            )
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

        distance = BibliographicRecordModel.embedding.cosine_distance(anchor.embedding)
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

        # Optimistically-available copies per record (D-G): take each copy's
        # latest snapshot (DISTINCT ON), then keep copies whose latest status is
        # NOT loaned/reserved/unavailable. A LEFT JOIN keeps never-observed
        # copies (NULL status), which COALESCE folds into "unknown" → available.
        # We pull (record_id, branch_code) per available copy so one pass yields
        # both the copy count and the distinct available-branch set.
        record_copy_ids = select(CopyModel.id).where(CopyModel.record_id.in_(ids))
        latest_status = (
            select(
                AvailabilitySnapshotModel.copy_id.label("copy_id"),
                AvailabilitySnapshotModel.status.label("status"),
            )
            .where(AvailabilitySnapshotModel.copy_id.in_(record_copy_ids))
            .distinct(AvailabilitySnapshotModel.copy_id)
            .order_by(
                AvailabilitySnapshotModel.copy_id,
                AvailabilitySnapshotModel.observed_at.desc(),
            )
            .subquery()
        )
        avail_stmt = (
            select(CopyModel.record_id, CopyModel.branch_code)
            .outerjoin(latest_status, latest_status.c.copy_id == CopyModel.id)
            .where(
                CopyModel.record_id.in_(ids),
                CopyModel.is_active.is_(True),
                func.coalesce(latest_status.c.status, AvailabilityStatus.UNKNOWN.value).notin_(
                    _BLOCKING_STATUSES
                ),
            )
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
    """Records with at least one *active* copy in one of `branch_codes`.

    ``None`` is the full catalogue (no condition). An empty list would match
    nothing, so callers pass ``None`` (not ``[]``) for "no scope".
    """
    if branch_codes is None:
        return None
    return (
        select(CopyModel.id)
        .where(
            CopyModel.record_id == BibliographicRecordModel.id,
            CopyModel.is_active.is_(True),
            CopyModel.branch_code.in_(branch_codes),
        )
        .exists()
    )


def _selected(selection: FacetSelection) -> list[ColumnElement[bool]]:
    """Equality conditions for the facet values picked in `selection`."""
    return [
        getattr(BibliographicRecordModel, dim) == getattr(selection, dim)
        for dim in FACET_DIMENSIONS
        if getattr(selection, dim) is not None
    ]
