"""HTTP integration tests for the catalogue navigator (browse + authors).

Same harness as test_catalog_http: real FastAPI app over ASGITransport
against a testcontainer Postgres, seeded through the production ingest path
so genre derivation runs exactly as it does on the crawler.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, text
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from testcontainers.postgres import PostgresContainer

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from sqlalchemy.ext.asyncio import AsyncSession

from bibliohack.catalog.domain.facet_cube import CubeScope, FacetCell, FacetCube
from bibliohack.catalog.infrastructure.absysnet.parser import ParsedCopy, ParsedRecord
from bibliohack.catalog.infrastructure.postgres.catalog_ingest_repository import (
    PostgresCatalogIngestRepository,
)
from bibliohack.catalog.infrastructure.postgres.catalog_read_repository import (
    PostgresCatalogReadRepository,
)
from bibliohack.catalog.infrastructure.postgres.facet_cube_source import (
    PostgresFacetCubeSource,
    PostgresScopedFacetCubes,
)
from bibliohack.holdings.infrastructure.postgres.branch_repository import PostgresBranchRepository
from bibliohack.identity.domain.user import Email, PasswordHash, User, UserId
from bibliohack.identity.infrastructure.postgres.models import UserModel
from bibliohack.identity.interfaces.http.dependencies import get_optional_user
from bibliohack.interfaces.http.app import create_app
from bibliohack.interfaces.http.dependencies import (
    get_catalogue_facets,
    get_scoped_facets,
    get_session,
)

pytestmark = pytest.mark.integration

# Records that ALSO hold a Sevilla copy, so availability can differ by branch
# (lets us tell "available at my library" apart from "available somewhere").
_EXTRA_SE01 = {1, 5}


def _copies_for(titn: int, signature: str | None) -> list[ParsedCopy]:
    """Copies to seed for a record: everyone at Huelva, a couple also at Sevilla."""
    copies = [
        ParsedCopy(
            branch_code="HU01",
            branch_name="Biblioteca Provincial de Huelva",
            signature=signature,
            barcode=f"BC{titn}",
        )
    ]
    if titn in _EXTRA_SE01:
        copies.append(
            ParsedCopy(
                branch_code="SE01",
                branch_name="Biblioteca Provincial de Sevilla",
                signature=signature,
                barcode=f"BC{titn}-SE",
            )
        )
    return copies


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
    from bibliohack.interfaces.http.dependencies import _engine_factory_pair

    _engine_factory_pair.cache_clear()
    command.upgrade(alembic_cfg, "head")
    yield async_url


_RECORDS = [
    # (titn, title, authors, pub_year, language, classification, signature)
    (
        1,
        "Cien años de soledad",
        ("García Márquez, Gabriel",),
        1967,
        "spa",
        "821.134.2-31",
        "N GAR cie",
    ),
    (
        2,
        "El amor en los tiempos del cólera",
        ("García Márquez, Gabriel",),
        1985,
        "spa",
        "821.134.2-31",
        "N GAR amo",
    ),
    (
        3,
        "Romancero gitano",
        ("García Lorca, Federico",),
        1928,
        "spa",
        '821.134.2-1"19"',
        "P GAR rom",
    ),
    (
        4,
        "La casa de Bernarda Alba",
        ("García Lorca, Federico",),
        1936,
        "spa",
        "821.134.2-2",
        "T GAR cas",
    ),
    (5, "Watchmen", ("Moore, Alan",), 1987, "eng", "741.5", "C MOO wat"),
    (6, "Historia de España", ("Vilar, Pierre",), 1978, "spa", "94(460)", None),
]


@pytest_asyncio.fixture(scope="module")
async def seeded(applied_db: str) -> AsyncIterator[str]:
    """Seed the module's six records once, through the real ingest path."""
    engine = create_async_engine(applied_db, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as s:
        await s.execute(
            text(
                "TRUNCATE bibliographic_records, scrape_tasks, copies, "
                "branches, contributors, subjects, isbns "
                "RESTART IDENTITY CASCADE"
            )
        )
        await s.commit()
    async with factory() as ingest, ingest.begin():
        repo = PostgresCatalogIngestRepository(ingest)
        for titn, title, authors, pub_year, language, classification, signature in _RECORDS:
            await repo.persist_parsed_record(
                parsed=ParsedRecord(
                    titn=titn,
                    title=title,
                    authors=authors,
                    publisher="Editorial",
                    pub_year=pub_year,
                    language=language,
                    classification=classification,
                    record_type="a",
                    bibliographic_level="m",
                ),
                copies=_copies_for(titn, signature),
                source_url=f"https://example.test/?TITN={titn}",
                source_hash=bytes([titn]) * 32,
            )
    # Seed snapshots to exercise optimistic availability (D-G):
    #   r1 HU01+SE01 available · r2 HU01 loaned · r5 HU01 loaned, SE01 available
    #   r3/r4/r6 HU01 left unobserved (no snapshot → optimistically available).
    # Older observations say the opposite, so only the LATEST one may count.
    async with factory() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT r.titn, c.branch_code, c.id FROM copies c "
                    "JOIN bibliographic_records r ON r.id = c.record_id"
                )
            )
        ).all()
        copy_id = {(titn, branch): cid for titn, branch, cid in rows}
        snapshots = [
            (copy_id[(1, "HU01")], "available"),
            (copy_id[(1, "SE01")], "available"),
            (copy_id[(2, "HU01")], "loaned"),
            (copy_id[(5, "HU01")], "loaned"),
            (copy_id[(5, "SE01")], "available"),
        ]
        stale = {"available": "loaned", "loaned": "available"}
        for cid, st in snapshots:
            for observed_at, status in (("now() - interval '2 days'", stale[st]), ("now()", st)):
                await s.execute(
                    text(
                        "INSERT INTO availability_snapshots (copy_id, observed_at, status) "
                        f"VALUES (:c, {observed_at}, :s)"
                    ),
                    {"c": cid, "s": status},
                )
        await s.commit()
    yield applied_db
    await engine.dispose()


@pytest_asyncio.fixture
async def client(seeded: str) -> AsyncIterator[AsyncClient]:
    app = create_app()
    engine = create_async_engine(seeded, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    app.dependency_overrides[get_catalogue_facets] = lambda: PostgresFacetCubeSource(factory)
    app.dependency_overrides[get_scoped_facets] = lambda: PostgresScopedFacetCubes(factory)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.clear()
    await engine.dispose()


async def test_browse_unfiltered_covers_the_whole_mirror(client: AsyncClient) -> None:
    # sort=newest pins the year-ordering assertion (the default sort is now
    # `relevance`; see test_browse_default_orders_by_relevance).
    r = await client.get("/catalog/browse", params={"sort": "newest"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 6
    years = [item["pub_year"] for item in body["items"]]
    assert years == sorted(years, reverse=True)
    # Facets present, with the ingest-derived genres counted.
    genre_counts = {f["value"]: f["count"] for f in body["facets"]["genre"]}
    assert genre_counts["narrative"] == 2
    assert genre_counts["poetry"] == 1
    assert genre_counts["drama"] == 1
    assert genre_counts["comic"] == 1
    assert genre_counts["unknown"] == 1  # the history book
    language_counts = {f["value"]: f["count"] for f in body["facets"]["language"]}
    assert language_counts == {"spa": 5, "eng": 1}


async def test_browse_default_orders_by_relevance(client: AsyncClient, seeded: str) -> None:
    """Default /browse sort is `relevance`: highest relevance_score leads, and
    each row carries its score. Scores are set directly (the recompute job is
    tested separately) and reset afterwards so the shared fixture stays clean."""
    engine = create_async_engine(seeded, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    # titn 3 highest, then 5, then 1; the rest stay 0.
    score_by_titn = {3: 0.9, 5: 0.6, 1: 0.3}
    try:
        async with factory() as s:
            for titn, score in score_by_titn.items():
                await s.execute(
                    text(
                        "UPDATE record_relevance SET score = :sc "
                        "WHERE record_id = (SELECT id FROM bibliographic_records WHERE titn = :t)"
                    ),
                    {"sc": score, "t": titn},
                )
            await s.commit()

        r = await client.get("/catalog/browse")  # no sort → relevance default
        assert r.status_code == 200, r.text
        items = r.json()["items"]
        # The three scored records lead, in descending score order.
        assert [it["titn"] for it in items[:3]] == [3, 5, 1]
        # The score is exposed on the summary.
        assert items[0]["relevance_score"] == pytest.approx(0.9)
        # Unscored records (score 0) come last, ordered by titn desc as tiebreak.
        assert [it["titn"] for it in items[3:]] == [6, 4, 2]
    finally:
        async with factory() as s:
            await s.execute(text("UPDATE record_relevance SET score = 0"))
            await s.commit()
        await engine.dispose()


async def test_browse_filters_compose(client: AsyncClient) -> None:
    r = await client.get(
        "/catalog/browse",
        params={"genre": "narrative", "language": "spa", "year_from": 1980, "year_to": 1990},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["titn"] == 2
    # Facet contract: the genre facet ignores the genre filter itself, so
    # poetry/drama stay visible (scoped to spa + year_from).
    genre_counts = {f["value"]: f["count"] for f in body["facets"]["genre"]}
    assert genre_counts["narrative"] == 1
    assert "poetry" not in genre_counts  # 1928 < year_from


async def test_browse_by_author_and_title_sort(client: AsyncClient) -> None:
    r = await client.get(
        "/catalog/browse",
        params={"author": "García Lorca, Federico", "sort": "title"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 2
    titles = [item["title"] for item in body["items"]]
    assert titles == sorted(titles)


async def test_browse_available_only_is_optimistic(client: AsyncClient) -> None:
    """Anonymous «solo disponibles» is now *optimistic* and network-wide (D-G/D-I):
    a record passes if any copy's latest status is available/unknown OR the copy
    has never been observed. Only the loaned-everywhere record (2) drops out."""
    r = await client.get("/catalog/browse", params={"available": "true", "limit": "100"})
    assert r.status_code == 200
    body = r.json()
    titns = {item["titn"] for item in body["items"]}
    # 1 available, 3/4/6 unobserved, 5 available at Sevilla → all included.
    # 2 (sole copy loaned) is excluded.
    assert titns == {1, 3, 4, 5, 6}
    assert body["total"] == 5


async def test_browse_exposes_optimistic_availability_fields(client: AsyncClient) -> None:
    """available_branch_codes / available_count reflect optimistic availability;
    available_at_primary is null for an anonymous caller (no primary branch)."""
    r = await client.get("/catalog/browse", params={"sort": "newest", "limit": "100"})
    assert r.status_code == 200
    items = {it["titn"]: it for it in r.json()["items"]}
    # Distinct optimistically-available branches, sorted.
    assert items[1]["available_branch_codes"] == ["HU01", "SE01"]
    assert items[2]["available_branch_codes"] == []  # sole copy loaned
    assert items[3]["available_branch_codes"] == ["HU01"]  # unobserved → optimistic
    assert items[5]["available_branch_codes"] == ["SE01"]  # HU01 loaned, SE01 available
    # available_count counts optimistic copies (not branches).
    assert items[1]["available_count"] == 2
    assert items[2]["available_count"] == 0
    assert items[3]["available_count"] == 1
    # No primary for an anonymous user.
    assert items[1]["available_at_primary"] is None


async def test_browse_available_at_primary_and_primary_scoped_filter(
    authed_client: AsyncClient,
) -> None:
    """For a signed-in reader whose primary branch is Huelva (HU01):
    available_at_primary tracks HU01 only, and «solo disponibles» means
    "available at MY library" — record 5 (available only at Sevilla) drops out
    even though it's available somewhere."""
    r = await authed_client.get("/catalog/browse", params={"sort": "newest", "limit": "100"})
    assert r.status_code == 200
    items = {it["titn"]: it for it in r.json()["items"]}
    assert items[1]["available_at_primary"] is True  # HU01 available
    assert items[2]["available_at_primary"] is False  # HU01 loaned
    assert items[3]["available_at_primary"] is True  # HU01 unobserved (optimistic)
    assert items[5]["available_at_primary"] is False  # HU01 loaned (SE01 doesn't count)

    r2 = await authed_client.get("/catalog/browse", params={"available": "true", "limit": "100"})
    titns = {it["titn"] for it in r2.json()["items"]}
    # Scoped to the primary branch: excludes 2 and 5 (both HU01-loaned).
    assert titns == {1, 3, 4, 6}


class _FixedCatalogueFacets:
    """A catalogue cube that disagrees with the seeded rows on purpose, so a
    response shows whether its counts came from the cube or from the table."""

    def __init__(self) -> None:
        self.loads = 0

    async def load(self) -> FacetCube:
        self.loads += 1
        return FacetCube(
            [
                FacetCell("narrative", "spa", "adult", "fiction", 700),
                FacetCell("poetry", "spa", "adult", "fiction", 200),
                FacetCell("narrative", "eng", "adult", "fiction", 100),
            ]
        )


class _FixedScopedFacets:
    """Scoped cubes that disagree with the seeded rows, recording what they're asked."""

    def __init__(self) -> None:
        self.scopes: list[CubeScope] = []

    async def load(self, scope: CubeScope) -> FacetCube:
        self.scopes.append(scope)
        return FacetCube([FacetCell("narrative", "spa", "adult", "fiction", 321)])


@pytest_asyncio.fixture
async def cube_client(seeded: str) -> AsyncIterator[tuple[AsyncClient, _FixedCatalogueFacets]]:
    app = create_app()
    engine = create_async_engine(seeded, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    facets = _FixedCatalogueFacets()
    scoped = _FixedScopedFacets()

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    app.dependency_overrides[get_catalogue_facets] = lambda: facets
    app.dependency_overrides[get_scoped_facets] = lambda: scoped
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        ac.scoped = scoped  # type: ignore[attr-defined]
        yield ac, facets
    app.dependency_overrides.clear()
    await engine.dispose()


async def _browse_counting_aggregates(
    client: AsyncClient, params: dict[str, str]
) -> tuple[dict[str, object], int]:
    """GET /catalog/browse and count the aggregate queries run over the catalogue."""
    aggregates: list[str] = []

    def _grab(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if "count(" in statement and "FROM bibliographic_records" in statement:
            aggregates.append(statement)

    event.listen(Engine, "before_cursor_execute", _grab)
    try:
        r = await client.get("/catalog/browse", params=params)
    finally:
        event.remove(Engine, "before_cursor_execute", _grab)
    assert r.status_code == 200, r.text
    return r.json(), len(aggregates)


async def test_unscoped_browse_counts_from_the_catalogue_cube(
    cube_client: tuple[AsyncClient, _FixedCatalogueFacets],
) -> None:
    """Launch blocker 2026-11-26: the front-door /browse took 13-15 s.

    Each view ran five scans of the 1.7M-row catalogue (a total plus one per
    facet). With only facet values picked, total and facets now come from the
    catalogue's facet cube, and the request runs no aggregate over the table.
    """
    client, facets = cube_client
    body, aggregates = await _browse_counting_aggregates(client, {"genre": "narrative"})

    assert aggregates == 0
    assert facets.loads == 1
    assert body["total"] == 800
    genre = {f["value"]: f["count"] for f in body["facets"]["genre"]}  # type: ignore[index]
    assert genre == {"narrative": 800, "poetry": 200}
    language = {f["value"]: f["count"] for f in body["facets"]["language"]}  # type: ignore[index]
    assert language == {"spa": 700, "eng": 100}
    # The page itself is still read live from the table.
    assert {item["titn"] for item in body["items"]} == {1, 2}  # type: ignore[index]


async def test_scoped_browse_counts_live_in_a_single_pass(
    cube_client: tuple[AsyncClient, _FixedCatalogueFacets],
) -> None:
    """An author or year filter narrows the set the counts are taken over to
    something too varied to cache: the request builds a cube for that set in
    one aggregate query, not five."""
    client, facets = cube_client
    body, aggregates = await _browse_counting_aggregates(
        client, {"author": "García Márquez, Gabriel", "genre": "poetry"}
    )

    assert aggregates == 1
    assert facets.loads == 0
    assert body["total"] == 0
    genre = {f["value"]: f["count"] for f in body["facets"]["genre"]}  # type: ignore[index]
    assert genre == {"narrative": 2}


async def test_available_browse_counts_from_the_scoped_cube(
    cube_client: tuple[AsyncClient, _FixedCatalogueFacets],
) -> None:
    """Launch blocker 2026-12-12: «solo disponibles» counted for ~5 min (every
    copy's latest snapshot, live). Its cube is now cached per scope, so the
    request runs no aggregate; an anonymous reader's scope is the network."""
    client, facets = cube_client
    body, aggregates = await _browse_counting_aggregates(
        client, {"available": "true", "genre": "narrative"}
    )
    assert aggregates == 0
    assert facets.loads == 0
    assert client.scoped.scopes == [CubeScope(available_only=True)]  # type: ignore[attr-defined]
    assert body["total"] == 321
    # The page is still read live: record 2's only copy is loaned.
    assert {item["titn"] for item in body["items"]} == {1}  # type: ignore[index]


async def test_narrowed_available_browse_counts_live(
    cube_client: tuple[AsyncClient, _FixedCatalogueFacets],
) -> None:
    client, _ = cube_client
    body, aggregates = await _browse_counting_aggregates(
        client, {"available": "true", "year_from": "1980"}
    )
    assert aggregates == 1
    assert client.scoped.scopes == []  # type: ignore[attr-defined]
    assert body["total"] == 1  # 5 (1987); 2 (1985) is loaned


def _counts(body: dict[str, object]) -> tuple[object, object]:
    return body["total"], body["facets"]


@pytest.mark.parametrize("params", [{"available": "true"}, {"library_scope": "full"}])
async def test_a_scoped_cube_counts_what_a_live_count_does(
    client: AsyncClient, params: dict[str, str]
) -> None:
    """The scoped cube is a shortcut, not a different answer: `year_from=0`
    keeps every seeded record but forces the live count to compare with.
    Network-wide «disponible» is computed as the catalogue minus the records
    with no copy on the shelf, so this pins that subtraction."""
    cached, _ = await _browse_counting_aggregates(client, params)
    live, aggregates = await _browse_counting_aggregates(client, {**params, "year_from": "0"})
    assert aggregates == 1
    assert _counts(cached) == _counts(live)
    assert cached["total"] == (5 if params.get("available") else 6)


async def test_a_readers_library_cube_counts_what_a_live_count_does(
    authed_client: AsyncClient,
) -> None:
    """Signed in, the default scope is the reader's libraries and «disponible»
    means "at my library" (HU01): both are part of the cached scope."""
    for params in ({}, {"available": "true"}):
        cached, _ = await _browse_counting_aggregates(authed_client, params)
        live, aggregates = await _browse_counting_aggregates(
            authed_client, {**params, "year_from": "0"}
        )
        assert aggregates == 1
        assert _counts(cached) == _counts(live)
    assert cached["total"] == 4  # 2 and 5 are loaned at HU01


def _is_page_query(statement: str) -> bool:
    return "ORDER BY bibliographic_records." in statement and "LIMIT" in statement


def _is_page_availability_query(statement: str) -> bool:
    return statement.startswith("SELECT copies.record_id, copies.branch_code")


async def _browse_plan(
    client: AsyncClient,
    seeded: str,
    params: dict[str, str],
    picks: Callable[[str], bool],
) -> str:
    """EXPLAIN the one statement of a browse that `picks` selects, with seq
    scans and sorts priced out — six rows would be seq-scanned and sorted
    whatever the indexes. The question is what the plan *can* read from an
    index, not what is cheapest on a toy table."""
    picked: list[tuple[str, object]] = []

    def _grab(
        _conn: object,
        _cursor: object,
        statement: str,
        parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if picks(statement):
            picked.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", _grab)
    try:
        r = await client.get("/catalog/browse", params=params)
    finally:
        event.remove(Engine, "before_cursor_execute", _grab)
    assert r.status_code == 200, r.text
    assert len(picked) == 1, picked
    statement, parameters = picked[0]

    engine = create_async_engine(seeded, future=True)
    try:
        async with engine.connect() as conn:
            for guc in ("enable_seqscan", "enable_sort", "enable_incremental_sort"):
                await conn.exec_driver_sql(f"SET {guc} = off")
            rows = await conn.exec_driver_sql("EXPLAIN " + statement, parameters)  # type: ignore[arg-type]
            return "\n".join(str(row[0]) for row in rows)
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("sort", "index"),
    [
        ("title", "ix_bibliographic_records_title_titn"),
        ("newest", "ix_bibliographic_records_newest"),
    ],
)
async def test_sorted_browse_reads_its_order_from_an_index(
    client: AsyncClient, seeded: str, sort: str, index: str
) -> None:
    """Launch blocker 2026-11-26: with the facet scans gone, the title sort
    still read and sorted the whole 1.7M-row catalogue for 24 rows — no index
    on `title`. Newest had the same problem: `ix_bibliographic_records_pub_year`
    can't produce `pub_year DESC NULLS LAST, titn DESC`."""
    plan = await _browse_plan(client, seeded, {"sort": sort}, _is_page_query)
    assert index in plan, plan
    assert " Sort " not in f" {plan} ", plan


# A per-copy probe of the snapshot hypertable: "latest observation of THIS copy".
_PER_COPY_PROBE = re.compile(r"Index Cond: \(copy_id = copies(_\d+)?\.id\)")


@pytest.mark.parametrize(
    ("params", "picks"),
    [
        ({}, _is_page_availability_query),
        ({"available": "true", "sort": "title"}, _is_page_query),
    ],
    ids=["page-availability", "available-only-filter"],
)
async def test_latest_availability_is_probed_per_copy(
    client: AsyncClient,
    seeded: str,
    params: dict[str, str],
    picks: Callable[[str], bool],
) -> None:
    """Launch blocker 2026-12-12: with the counts cached, browse still spent
    2.4 s of its ~3 s on one statement — "which copies of these 24 records are
    available". Its `DISTINCT ON (copy_id)` subquery read all 1.6 GB of
    `availability_snapshots` (11.8M rows) to keep 1,564. The latest status
    of a copy is one backward step down `(copy_id, observed_at)`; the plan
    must take that step per copy, never derive it from the whole table.

    Seq scans are priced out, so even the old shape *can* probe per copy here;
    what gives it away is the `Unique` that de-duplicates snapshots — and the
    planner is free to feed that Unique from a full scan, as it did in prod."""
    plan = await _browse_plan(client, seeded, params, picks)
    assert _PER_COPY_PROBE.search(plan), plan
    assert "Unique" not in plan, plan
    # Since 0026 the step is a primary-key lookup in the read model; the
    # 11.8M-row hypertable stays out of the request path.
    assert "copy_latest_status" in plan, plan
    assert "availability_snapshots" not in plan, plan


async def test_browse_rejects_unknown_genre(client: AsyncClient) -> None:
    r = await client.get("/catalog/browse", params={"genre": "telenovela"})
    assert r.status_code == 422


async def test_authors_directory_and_search(client: AsyncClient) -> None:
    r = await client.get("/catalog/authors")
    assert r.status_code == 200
    items = r.json()["items"]
    by_name = {a["name"]: a["records"] for a in items}
    assert by_name["García Márquez, Gabriel"] == 2
    assert by_name["García Lorca, Federico"] == 2
    # Most-represented first; search narrows by substring, case-insensitively.
    r = await client.get("/catalog/authors", params={"q": "lorca"})
    names = [a["name"] for a in r.json()["items"]]
    assert names == ["García Lorca, Federico"]


@pytest_asyncio.fixture
async def authed_client(seeded: str) -> AsyncIterator[AsyncClient]:
    """A client signed in as a reader who follows Huelva (HU01) as primary.

    Seeds a real user + follow row (FK-backed), then overrides `get_optional_user`
    with a matching stub so the catalog router resolves HU01 as the primary
    branch. Cleans up the user/follow afterwards so the module fixture stays
    reusable across tests.
    """
    engine = create_async_engine(seeded, future=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    user_uuid = uuid4()
    async with factory() as s:
        s.add(
            UserModel(
                id=user_uuid,
                email=f"reader-{user_uuid}@example.test",
                password_hash="x",
                email_verified=True,
            )
        )
        await s.flush()
        await PostgresBranchRepository(s).set_followed(str(user_uuid), ["HU01"])
        await s.commit()

    stub = User(
        user_id=UserId(value=user_uuid),
        email=Email("reader@example.test"),
        password_hash=PasswordHash("x"),
        email_verified=True,
    )

    app = create_app()

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = _override_get_session
    app.dependency_overrides[get_catalogue_facets] = lambda: PostgresFacetCubeSource(factory)
    app.dependency_overrides[get_scoped_facets] = lambda: PostgresScopedFacetCubes(factory)
    app.dependency_overrides[get_optional_user] = lambda: stub
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
    app.dependency_overrides.clear()
    async with factory() as s:
        await s.execute(
            text("DELETE FROM user_followed_branches WHERE user_id = :u"), {"u": user_uuid}
        )
        await s.execute(text("DELETE FROM users WHERE id = :u"), {"u": user_uuid})
        await s.commit()
    await engine.dispose()


async def test_a_record_with_no_active_copy_is_not_available(
    client: AsyncClient, seeded: str
) -> None:
    """The other way to be off the shelf: every copy withdrawn (`is_active`
    false), with no snapshot to say so. The network-wide cube must leave it
    out just as the live count does."""
    engine = create_async_engine(seeded, future=True)
    record_id, copy_id = uuid4(), uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO bibliographic_records (id, titn, title, source_url, "
                    "source_hash, pub_year) VALUES (:r, 77, 'Retirado', 'https://e.test', "
                    ":h, 2001)"
                ),
                {"r": record_id, "h": b"\x07" * 32},
            )
            await conn.execute(
                text(
                    "INSERT INTO copies (id, record_id, branch_code, barcode, is_active) "
                    "VALUES (:c, :r, 'HU01', 'BC77', false)"
                ),
                {"c": copy_id, "r": record_id},
            )
        cached, _ = await _browse_counting_aggregates(client, {"available": "true"})
        live, _ = await _browse_counting_aggregates(client, {"available": "true", "year_from": "0"})
        assert _counts(cached) == _counts(live)
        assert cached["total"] == 5
    finally:
        async with engine.begin() as conn:
            await conn.execute(text("DELETE FROM copies WHERE id = :c"), {"c": copy_id})
            await conn.execute(
                text("DELETE FROM bibliographic_records WHERE id = :r"), {"r": record_id}
            )
        await engine.dispose()


async def test_without_cached_cubes_the_repository_counts_live(seeded: str) -> None:
    """Cubes are an optimisation the caller injects: a bare repository (the CLI,
    tests) gives the same answer by counting."""
    engine = create_async_engine(seeded, future=True)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            page = await PostgresCatalogReadRepository(session).browse(available_only=True)
        assert page.total == 5
    finally:
        await engine.dispose()
