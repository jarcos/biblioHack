"""API database sessions give up on a query; crawler sessions don't.

Launch blocker 2026-12-12: a «solo disponibles» browse counted for ~5 min.
The proxy gave up long before, but Postgres kept going — the API had no
`statement_timeout`, so every abandoned request left a full scan running
(the same way ~100 `covers` queries had piled up for days). The API now caps
each statement; the crawler, whose recompute/backfill queries are long on
purpose, keeps no cap.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Annotated

import pytest
import pytest_asyncio
from fastapi import Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: TC002 (FastAPI resolves it at runtime)
from testcontainers.postgres import PostgresContainer

from bibliohack.interfaces.http.app import create_app
from bibliohack.interfaces.http.dependencies import _engine_factory_pair, get_session
from bibliohack.interfaces.http.errors import TIMEOUT_DETAIL
from bibliohack.shared.infrastructure.composition import transactional_session
from bibliohack.shared.infrastructure.settings import get_settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def database_url() -> Iterator[str]:
    container = PostgresContainer(image="timescale/timescaledb-ha:pg16")
    container.start()
    try:
        yield container.get_connection_url().replace("postgresql+psycopg2", "postgresql+asyncpg")
    finally:
        container.stop()


@pytest_asyncio.fixture
async def api_timeout(database_url: str, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[float]:
    """Point the settings at the container with a short API statement timeout."""
    seconds = 0.5
    monkeypatch.setenv("DATABASE_URL", database_url)
    monkeypatch.setenv("API_STATEMENT_TIMEOUT_SECONDS", str(seconds))
    get_settings.cache_clear()
    _engine_factory_pair.cache_clear()
    yield seconds
    engine, _ = _engine_factory_pair(get_settings())
    await engine.dispose()
    _engine_factory_pair.cache_clear()
    monkeypatch.undo()
    get_settings.cache_clear()
    assert "API_STATEMENT_TIMEOUT_SECONDS" not in os.environ


async def _show_statement_timeout(session: AsyncSession) -> str:
    return str((await session.execute(text("SHOW statement_timeout"))).scalar_one())


async def test_api_sessions_carry_the_statement_timeout(api_timeout: float) -> None:
    sessions = get_session(get_settings())
    session = await anext(sessions)
    try:
        assert await _show_statement_timeout(session) == f"{int(api_timeout * 1000)}ms"
    finally:
        await sessions.aclose()


async def test_crawler_sessions_have_no_statement_timeout(api_timeout: float) -> None:
    del api_timeout  # same settings; the crawler engine just ignores the cap
    async with transactional_session() as session:
        assert await _show_statement_timeout(session) == "0"


async def test_a_query_that_outruns_the_timeout_answers_503(api_timeout: float) -> None:
    app = create_app()

    @app.get("/__slow")
    async def _slow(session: Annotated[AsyncSession, Depends(get_session)]) -> dict[str, str]:
        await session.execute(text("SELECT pg_sleep(:s)"), {"s": api_timeout * 4})
        return {"status": "finished"}

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/__slow")
    assert r.status_code == 503, r.text
    assert r.json() == {"detail": TIMEOUT_DETAIL}
