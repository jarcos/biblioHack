"""The query rewriter is shared by every request of a process.

One instance per process, so its cache of rewritten queries outlives a request.
Without an OpenRouter key there is nothing to call and search runs literally.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from bibliohack.catalog.infrastructure.llm.openrouter_query_rewriter import NullQueryRewriter
from bibliohack.catalog.infrastructure.llm.rewriter_decorators import CachedQueryRewriter
from bibliohack.interfaces.http.dependencies import _query_rewriter_for, get_query_rewriter
from bibliohack.shared.infrastructure.settings import Settings

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    _query_rewriter_for.cache_clear()
    yield
    _query_rewriter_for.cache_clear()


def test_without_a_key_search_runs_the_literal_query() -> None:
    assert isinstance(get_query_rewriter(Settings(openrouter_api_key="")), NullQueryRewriter)


def test_every_request_shares_one_cached_rewriter() -> None:
    settings = Settings(openrouter_api_key="k")
    first = get_query_rewriter(settings)
    assert isinstance(first, CachedQueryRewriter)
    assert get_query_rewriter(settings) is first


def test_a_search_waits_at_most_a_second_and_a_half_for_the_rewrite() -> None:
    assert Settings().query_rewrite_budget_seconds == 1.5
