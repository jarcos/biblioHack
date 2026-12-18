"""BGE-M3 via OpenRouter's embeddings API — hosted, no local compute.

Same model and the same 1024-d vectors as the Hugging Face adapter, so the
stored vectors and the HNSW index stay valid; only the provider changes.
Added 2026-11-26 when Hugging Face stopped giving free accounts any Inference
credits (every call answered 402 Payment Required). OpenRouter routes
`baai/bge-m3` to DeepInfra or Parasail at about $0.01 per million tokens, so
embedding the whole ~1.7M-record mirror costs around a dollar, on the key the
app already uses for rationales and query rewriting.

The endpoint is OpenAI-compatible: POST `{base_url}/embeddings` with
`{"model", "input": [...]}`, answer `{"data": [{"index", "embedding"}, ...]}`.
Implements the synchronous `Embedder` port; the embed pipeline decides batch
sizes and pacing.
"""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from collections.abc import Sequence

_DIM = 1024
DEFAULT_MODEL = "baai/bge-m3"
DEFAULT_QUERY_CACHE_SIZE = 512
# A query normally answers in ~0.4 s, but on the NAS (2026-12-18) 5 of ~60
# calls took 7-8 s. After this long without an answer a second request goes
# out and the first to come back wins; past the deadline the search falls back
# to keyword (the caller catches the error) instead of waiting for the tail.
DEFAULT_HEDGE_AFTER_SECONDS = 1.0
DEFAULT_QUERY_DEADLINE_SECONDS = 2.0


class OpenRouterEmbedder:
    """`Embedder` backed by OpenRouter's OpenAI-compatible embeddings API."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        model: str = DEFAULT_MODEL,
        timeout_seconds: float = 60.0,
        query_cache_size: int = DEFAULT_QUERY_CACHE_SIZE,
        hedge_after_seconds: float = DEFAULT_HEDGE_AFTER_SECONDS,
        query_deadline_seconds: float = DEFAULT_QUERY_DEADLINE_SECONDS,
    ) -> None:
        self._api_key = api_key
        self._endpoint = f"{base_url.rstrip('/')}/embeddings"
        self._model = model
        self._timeout = timeout_seconds
        # One client for the life of the embedder: a client per call paid a TLS
        # handshake each time (0.55 s median against 0.34 s, NAS 2026-12-18).
        # httpx clients are thread-safe; search calls this from worker threads.
        self._client = httpx.Client(timeout=timeout_seconds)
        # Recent query vectors (a search is repeated: paging, a reload, the
        # same title from two readers). Only queries; documents are batch work.
        self._query_cache: OrderedDict[str, list[float]] = OrderedDict()
        self._query_cache_size = query_cache_size
        self._query_lock = threading.Lock()
        self._hedge_after = hedge_after_seconds
        self._query_deadline = query_deadline_seconds
        self._hedges = ThreadPoolExecutor(max_workers=8, thread_name_prefix="embed-hedge")

    @property
    def dimensions(self) -> int:
        return _DIM

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return self._embed(list(texts))

    def embed_query(self, text: str) -> list[float]:
        key = text.strip()
        with self._query_lock:
            cached = self._query_cache.get(key)
            if cached is not None:
                self._query_cache.move_to_end(key)
                return list(cached)
        vector = self._embed_query_hedged(text)
        if self._query_cache_size > 0:
            with self._query_lock:
                self._query_cache[key] = vector
                while len(self._query_cache) > self._query_cache_size:
                    self._query_cache.popitem(last=False)
        return list(vector)

    def _embed_query_hedged(self, text: str) -> list[float]:
        """The query's vector from whichever of up to two requests answers first.

        A second request goes out after `hedge_after` seconds of silence, or at
        once if the first one fails. Raises the last error when both fail, and
        `TimeoutError` when neither answers within the deadline.
        """
        started = time.monotonic()
        deadline = started + self._query_deadline
        pending: set[Future[list[float]]] = {self._hedges.submit(self._embed_one, text)}
        hedged = False
        error: BaseException | None = None
        while True:
            now = time.monotonic()
            wake = deadline if hedged else min(started + self._hedge_after, deadline)
            done, pending = wait(pending, timeout=max(0.0, wake - now), return_when=FIRST_COMPLETED)
            for future in done:
                if future.exception() is None:
                    for loser in pending:
                        loser.cancel()
                    return future.result()
                error = future.exception()
            if time.monotonic() >= deadline:
                msg = f"no embedding within {self._query_deadline:.1f} s"
                raise TimeoutError(msg)
            if not hedged:
                pending.add(self._hedges.submit(self._embed_one, text))
                hedged = True
            elif not pending:
                assert error is not None
                raise error

    def _embed_one(self, text: str) -> list[float]:
        return self._embed([text], timeout=self._query_deadline)[0]

    def _embed(self, texts: list[str], *, timeout: float | None = None) -> list[list[float]]:
        if not texts:
            return []
        response = self._client.post(
            self._endpoint,
            headers={"Authorization": f"Bearer {self._api_key}"},
            json={"model": self._model, "input": texts},
            timeout=timeout if timeout is not None else self._timeout,
        )
        response.raise_for_status()
        vectors = _vectors_in_input_order(response.json())
        if len(vectors) != len(texts):
            msg = f"OpenRouter returned {len(vectors)} embeddings for {len(texts)} inputs"
            raise ValueError(msg)
        return [_l2_normalize(v) for v in vectors]


def _vectors_in_input_order(payload: object) -> list[list[float]]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        msg = "unexpected embeddings payload from OpenRouter"
        raise ValueError(msg)
    ordered = sorted(data, key=lambda item: int(item["index"]))
    return [[float(x) for x in item["embedding"]] for item in ordered]


def _l2_normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / norm for x in vector]
