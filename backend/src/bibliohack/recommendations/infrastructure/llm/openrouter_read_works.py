"""OpenRouter `ReadWorkSpotter` — which candidates the reader has read under another title.

The catalogue doesn't say that «Fundación» is «Foundation», so a shelf imported
in English gets its own books recommended in Spanish. One chat call compares
each candidate with the shelf books of the same author, a handful. It only takes
books off the list: an answer that names a title not on the shelf is ignored, and
on any failure nothing is taken off.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import httpx
import structlog

if TYPE_CHECKING:
    from collections.abc import Sequence

    from bibliohack.recommendations.application.ports import Candidate

_SYSTEM_PROMPT = (
    "Te doy libros leídos y candidatos del mismo autor. Di qué candidatos son la misma "
    "obra que un libro leído, aunque el título esté en otro idioma o sea otra edición "
    "(una antología o un volumen distinto NO es la misma obra). Responde SOLO con JSON: "
    '{"número de candidato": "título leído"}; {} si no hay ninguno.'
)


class OpenRouterReadWorkSpotter:
    """Concrete `ReadWorkSpotter` over OpenRouter's chat completions API."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = "https://openrouter.ai/api/v1",
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._transport = transport  # injectable for tests

    async def already_read(self, candidates: Sequence[Candidate]) -> frozenset[str]:
        asked = [candidate for candidate in candidates if candidate.shelf_by_author]
        if not asked:
            return frozenset()
        read = list(dict.fromkeys(title for c in asked for title in c.shelf_by_author))
        prompt = (
            "Leídos:\n"
            + "\n".join(f"- {title}" for title in read)
            + "\n\nCandidatos:\n"
            + "\n".join(
                f"{index}. {candidate.title.split(' / ')[0]} — {candidate.author}"
                for index, candidate in enumerate(asked, start=1)
            )
        )
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={
                        "model": self._model,
                        "messages": [
                            {"role": "system", "content": _SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                    },
                )
                response.raise_for_status()
                content = str(response.json()["choices"][0]["message"]["content"])
            # The model may wrap the object in a ```json fence.
            answer = json.loads(content[content.find("{") : content.rfind("}") + 1])
            return frozenset(
                candidate.record_id
                for index, candidate in enumerate(asked, start=1)
                if answer.get(str(index)) in candidate.shelf_by_author
            )
        except Exception as exc:  # best-effort by contract (see module docstring)
            structlog.get_logger().warning(
                "recommendations.read_works_failed",
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return frozenset()


class NullReadWorkSpotter:
    """No-API-key fallback: every candidate stays."""

    async def already_read(self, candidates: Sequence[Candidate]) -> frozenset[str]:
        return frozenset()
