"""OpenRouterReadWorkSpotter tests — httpx.MockTransport, no network."""

from __future__ import annotations

import json

import httpx
import pytest

from bibliohack.recommendations.application.ports import Candidate
from bibliohack.recommendations.infrastructure.llm.openrouter_read_works import (
    NullReadWorkSpotter,
    OpenRouterReadWorkSpotter,
)

SHELF = ("Foundation (Foundation, #1)", "I, Robot (Robot, #0.1)")
CANDIDATES = (
    Candidate("rec-0", "Ubik.", "Dick, Philip K.", 0.9),
    Candidate("rec-1", "Memorias / Isaac Asimov.", "Asimov, Isaac", 0.9, shelf_by_author=SHELF),
    Candidate("rec-2", "Fundación / Isaac Asimov.", "Asimov, Isaac", 0.8, shelf_by_author=SHELF),
)


def _spotter(answer: httpx.Response, sent: list[str] | None = None) -> OpenRouterReadWorkSpotter:
    def handler(request: httpx.Request) -> httpx.Response:
        if sent is not None:
            sent.append(json.loads(request.content)["messages"][1]["content"])
        return answer

    return OpenRouterReadWorkSpotter(api_key="k", model="m", transport=httpx.MockTransport(handler))


def _says(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def test_it_asks_only_about_candidates_whose_author_is_on_the_shelf() -> None:
    sent: list[str] = []
    spotter = _spotter(_says('```json\n{"2": "Foundation (Foundation, #1)"}\n```'), sent)

    assert await spotter.already_read(CANDIDATES) == {"rec-2"}
    assert "Ubik" not in sent[0]
    assert "- Foundation (Foundation, #1)\n- I, Robot (Robot, #0.1)\n" in sent[0]
    assert "2. Fundación — Asimov, Isaac" in sent[0]


@pytest.mark.parametrize(
    "answer",
    [
        _says("{}"),
        _says('{"1": "Un título que no está en la estantería"}'),
        _says("ninguno"),
        httpx.Response(500, text="boom"),
    ],
)
async def test_without_a_clear_answer_every_candidate_stays(answer: httpx.Response) -> None:
    assert await _spotter(answer).already_read(CANDIDATES) == frozenset()


async def test_nothing_to_compare_makes_no_call() -> None:
    sent: list[str] = []
    assert await _spotter(_says("{}"), sent).already_read(CANDIDATES[:1]) == frozenset()
    assert sent == []
    assert await NullReadWorkSpotter().already_read(CANDIDATES) == frozenset()
