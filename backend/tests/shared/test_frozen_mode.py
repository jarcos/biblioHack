"""Hibernation ("frozen") mode: the API says so and stops calling paid services.

While the project is paused the crawler is off, so availability stops being
reliable (the web shows a «datos congelados» notice) and nothing may depend on
OpenRouter: semantic search degrades to keyword search, the recommender writes
no LLM rationales.
"""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING

import pytest

from bibliohack.catalog.infrastructure.llm.openrouter_query_rewriter import NullQueryRewriter
from bibliohack.interfaces.http.dependencies import (
    _query_rewriter_for,
    get_embedder,
    get_query_rewriter,
)
from bibliohack.recommendations.infrastructure.llm.openrouter_rationales import (
    OpenRouterRationaleWriter,
)
from bibliohack.recommendations.interfaces.http.dependencies import (
    get_cold_start_classifier,
    get_rationale_writer,
    get_read_work_spotter,
)
from bibliohack.shared.infrastructure.settings import Settings

if TYPE_CHECKING:
    from fastapi.testclient import TestClient


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    _query_rewriter_for.cache_clear()


def _settings(**kw: object) -> Settings:
    return Settings(_env_file=None, openrouter_api_key="k", **kw)  # type: ignore[call-arg,arg-type]


def test_defaults_are_awake() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]

    assert settings.frozen_since is None
    assert settings.semantic_search_enabled is True


def test_frozen_since_is_read_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FROZEN_SINCE", "2026-12-20")

    assert Settings(_env_file=None).frozen_since == date(2026, 12, 20)  # type: ignore[call-arg]


def test_status_reports_an_awake_system(client: TestClient) -> None:
    body = client.get("/api/status").json()

    assert body == {"frozen_since": None, "semantic_search": True}


def test_status_reports_the_freeze_date_and_disabled_semantic_search(
    client: TestClient,
) -> None:
    from bibliohack.shared.infrastructure.settings import get_settings

    client.app.dependency_overrides[get_settings] = lambda: Settings(  # type: ignore[attr-defined]
        _env_file=None,  # type: ignore[call-arg]
        frozen_since=date(2026, 12, 20),
        semantic_search_enabled=False,
    )
    try:
        body = client.get("/api/status").json()
    finally:
        client.app.dependency_overrides.pop(get_settings, None)  # type: ignore[attr-defined]

    assert body == {"frozen_since": "2026-12-20", "semantic_search": False}


def test_awake_with_a_key_semantic_search_has_its_collaborators() -> None:
    settings = _settings()

    assert get_embedder(settings) is not None
    assert not isinstance(get_query_rewriter(settings), NullQueryRewriter)
    writer = get_rationale_writer(settings)
    assert isinstance(writer, OpenRouterRationaleWriter)
    assert writer.model == settings.recommendation_rationale_model
    assert type(get_read_work_spotter(settings)).__name__ == "OpenRouterReadWorkSpotter"


def test_semantic_search_disabled_calls_no_paid_service() -> None:
    settings = _settings(semantic_search_enabled=False)

    assert get_embedder(settings) is None
    assert isinstance(get_query_rewriter(settings), NullQueryRewriter)
    assert type(get_rationale_writer(settings)).__name__ == "NullRationaleWriter"
    assert type(get_read_work_spotter(settings)).__name__ == "NullReadWorkSpotter"
    assert type(get_cold_start_classifier(settings)).__name__ == "NullColdStartClassifier"
