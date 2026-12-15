"""ServerTiming: per-request step durations, rendered as a `Server-Timing` header."""

from __future__ import annotations

import pytest

from bibliohack.interfaces.http.server_timing import ServerTiming, TimedCalls


class _Clock:
    """A clock that advances by a fixed step each time it is read."""

    def __init__(self, step: float) -> None:
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        self._now += self._step
        return self._now


def test_an_empty_timing_renders_no_header() -> None:
    assert ServerTiming().header() == ""


def test_a_measured_step_renders_in_milliseconds() -> None:
    timing = ServerTiming(clock=_Clock(0.25))
    with timing.measure("embed"):
        pass
    assert timing.header() == "embed;dur=250.0"


def test_repeated_steps_add_up_and_keep_first_seen_order() -> None:
    timing = ServerTiming(clock=_Clock(0.1))
    with timing.measure("db"):
        pass
    with timing.measure("embed"):
        pass
    with timing.measure("db"):
        pass
    assert timing.header() == "db;dur=200.0, embed;dur=100.0"


def test_a_step_that_raises_is_still_measured() -> None:
    timing = ServerTiming(clock=_Clock(0.5))
    with pytest.raises(RuntimeError), timing.measure("rewrite"):
        raise RuntimeError
    assert timing.header() == "rewrite;dur=500.0"


def test_total_is_measured_from_creation() -> None:
    timing = ServerTiming(clock=_Clock(1.0))
    with timing.measure("db"):
        pass
    # created at 1.0, db read 2.0→3.0, total read at 4.0 → 3000 ms
    assert timing.header(total=True) == "db;dur=1000.0, total;dur=3000.0"


class _Repo:
    label = "repo"

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def search(self, query: str) -> str:
        self.calls.append(query)
        return f"page for {query}"

    def describe(self) -> str:
        return "a sync method"


async def test_timed_calls_times_async_methods_and_returns_their_result() -> None:
    timing = ServerTiming(clock=_Clock(0.01))
    repo = _Repo()
    proxy = TimedCalls(repo, step="db", timing=timing)

    assert await proxy.search("cercas") == "page for cercas"
    assert repo.calls == ["cercas"]
    assert timing.header() == "db;dur=10.0"


async def test_timed_calls_passes_sync_methods_and_attributes_through_untimed() -> None:
    timing = ServerTiming(clock=_Clock(0.01))
    proxy = TimedCalls(_Repo(), step="db", timing=timing)

    assert proxy.describe() == "a sync method"
    assert proxy.label == "repo"
    assert timing.header() == ""
