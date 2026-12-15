"""Per-request step durations, sent back as a `Server-Timing` header.

A request creates one `ServerTiming`, wraps the collaborators it wants timed
(each step is named: `rewrite`, `embed`, `db`…) and, on the way out, renders
`header(total=True)`. The header is the W3C Server-Timing format
(`name;dur=<ms>`), which browsers show in the network panel and `curl -D -`
prints, so a slow search can be broken down from outside the server — with
no ssh, no logs and no tracing backend.
"""

from __future__ import annotations

import inspect
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator


class ServerTiming:
    """Accumulates named step durations for one request."""

    def __init__(self, *, clock: Callable[[], float] = time.perf_counter) -> None:
        self._clock = clock
        self._started = clock()
        self._steps: dict[str, float] = {}

    @contextmanager
    def measure(self, step: str) -> Iterator[None]:
        """Time the block under `step`; repeated steps add up."""
        began = self._clock()
        try:
            yield
        finally:
            self._steps[step] = self._steps.get(step, 0.0) + self._clock() - began

    def header(self, *, total: bool = False) -> str:
        """The `Server-Timing` value, steps in first-seen order, in ms."""
        steps = dict(self._steps)
        if total:
            steps["total"] = self._clock() - self._started
        return ", ".join(f"{name};dur={seconds * 1000:.1f}" for name, seconds in steps.items())


class TimedCalls:
    """Proxy that times every coroutine method of `inner` under one step.

    For loosely-typed collaborators such as the read repository; anything that
    isn't an async method (attributes, sync methods) passes through untimed.
    """

    def __init__(self, inner: object, *, step: str, timing: ServerTiming) -> None:
        self._inner = inner
        self._step = step
        self._timing = timing

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._inner, name)
        if not inspect.iscoroutinefunction(attribute):
            return attribute

        async def timed(*args: Any, **kwargs: Any) -> Any:
            with self._timing.measure(self._step):
                return await attribute(*args, **kwargs)

        return timed
