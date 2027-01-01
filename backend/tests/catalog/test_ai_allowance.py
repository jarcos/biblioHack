"""The public search spends money on hosted models, so that spending has a ceiling.

Past it a search still answers, by keyword: the same degradation as a provider
outage, never an error.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from bibliohack.catalog.application.dto import SearchPage
from bibliohack.catalog.infrastructure.postgres.catalog_read_repository import (
    PostgresCatalogReadRepository,
)
from bibliohack.catalog.interfaces.http.ai_allowance import AiAllowance, needs_ai
from bibliohack.interfaces.http.app import create_app
from bibliohack.interfaces.http.dependencies import (
    get_embedder,
    get_query_rewriter,
    get_rate_limiter,
    get_session,
)

if TYPE_CHECKING:
    from collections.abc import Iterator


class CountingLimiter:
    def __init__(self) -> None:
        self.hits: dict[str, int] = {}

    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool:
        assert window_seconds > 0
        self.hits[key] = self.hits.get(key, 0) + 1
        return self.hits[key] <= limit


async def test_one_caller_cannot_spend_everyones_allowance() -> None:
    limiter = CountingLimiter()
    noisy = AiAllowance(limiter, caller="1.1.1.1", per_caller=2, per_day=100)
    quiet = AiAllowance(limiter, caller="2.2.2.2", per_caller=2, per_day=100)

    assert [await noisy.take() for _ in range(4)] == [True, True, False, False]
    assert await quiet.take() is True
    # What was refused to one caller doesn't count against the daily total.
    assert limiter.hits["search-ai:day"] == 3


async def test_the_daily_ceiling_holds_across_callers() -> None:
    limiter = CountingLimiter()
    taken = [
        await AiAllowance(limiter, caller=f"10.0.0.{n}", per_caller=5, per_day=3).take()
        for n in range(5)
    ]
    assert taken == [True, True, True, False, False]


@pytest.mark.parametrize(
    ("query", "mode", "rewrite", "expected"),
    [
        ("quijote", "keyword", True, False),
        ("quijote", "semantic", False, True),
        ("quijote", "hybrid", True, True),
        ("lo último de Irene Vallejo", "keyword", True, True),
        ("lo último de Irene Vallejo", "keyword", False, False),
    ],
)
def test_only_searches_that_call_a_model_are_counted(
    query: str, mode: str, rewrite: bool, expected: bool
) -> None:
    assert needs_ai(query, mode=mode, rewrite=rewrite) is expected


class ForbiddenModel:
    """Neither an embedder nor a rewriter may be called past the allowance."""

    dimensions = 1024

    def embed_query(self, text: str) -> list[float]:
        raise AssertionError(text)

    async def rewrite(self, query: str) -> None:
        raise AssertionError(query)


class DenyAllLimiter:
    async def hit(self, key: str, *, limit: int, window_seconds: int) -> bool:
        return False


@pytest.fixture
def spent_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    async def _search(
        _self: object, *, query: str, limit: int, offset: int, **_: object
    ) -> SearchPage:
        return SearchPage(query=query, items=(), total=0, limit=limit, offset=offset)

    monkeypatch.setattr(PostgresCatalogReadRepository, "search", _search)
    app = create_app()
    app.dependency_overrides[get_session] = lambda: None
    app.dependency_overrides[get_embedder] = ForbiddenModel
    app.dependency_overrides[get_query_rewriter] = ForbiddenModel
    app.dependency_overrides[get_rate_limiter] = DenyAllLimiter
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
@pytest.mark.parametrize("rewrite", ["true", "false"])
def test_past_the_allowance_the_search_answers_by_keyword(
    spent_client: TestClient, mode: str, rewrite: str
) -> None:
    response = spent_client.get(
        "/catalog/search",
        params={"q": "lo último de Irene Vallejo", "mode": mode, "rewrite": rewrite},
    )
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "keyword"


def test_a_query_longer_than_any_title_is_rejected(spent_client: TestClient) -> None:
    assert spent_client.get("/catalog/search", params={"q": "a" * 300}).status_code == 200
    assert spent_client.get("/catalog/search", params={"q": "a" * 301}).status_code == 422
