"""The API's embedder lives as long as the process.

Its HTTP connection and its recent-query cache only help if the next request
meets the same object; built per request they were thrown away each time.
"""

from __future__ import annotations

from bibliohack.interfaces.http.dependencies import get_embedder
from bibliohack.shared.infrastructure.settings import Settings


def _settings(key: str = "or-key") -> Settings:
    return Settings.model_validate({"openrouter_api_key": key})


def test_requests_share_one_embedder() -> None:
    assert get_embedder(_settings()) is get_embedder(_settings())


def test_a_changed_credential_gets_its_own_embedder() -> None:
    assert get_embedder(_settings("one")) is not get_embedder(_settings("two"))


def test_without_a_credential_there_is_no_embedder() -> None:
    assert get_embedder(_settings("")) is None
