"""An import the worker never finished doesn't stay «running» for ever.

Every push to `main` recreates the worker's container. A job caught halfway
stayed `running`: nothing claims that state, and the web polled it without end.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING

import dramatiq

from bibliohack.reading_history.application.use_cases.recover_interrupted_imports import (
    RecoverInterruptedImports,
)
from bibliohack.reading_history.infrastructure.dramatiq import actors, recovery

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    import pytest


class FakeJobs:
    def __init__(self, waiting: list[str]) -> None:
        self.waiting = waiting
        self.max_age: timedelta | None = None

    async def requeue_interrupted(self, *, max_age: timedelta) -> list[str]:
        self.max_age = max_age
        return self.waiting


class RecordingQueue:
    def __init__(self) -> None:
        self.enqueued: list[str] = []

    def enqueue(self, job_id: str) -> None:
        self.enqueued.append(job_id)


async def test_every_waiting_job_is_sent_to_the_worker_again() -> None:
    jobs, queue = FakeJobs(["a", "b"]), RecordingQueue()

    assert await RecoverInterruptedImports(jobs=jobs, queue=queue).execute() == 2

    assert queue.enqueued == ["a", "b"]
    # A job that kills the worker each time must not be retried for ever.
    assert jobs.max_age == timedelta(hours=24)


def test_the_worker_recovers_when_it_boots(monkeypatch: pytest.MonkeyPatch) -> None:
    booted: list[bool] = []

    async def _recover() -> int:
        booted.append(True)
        return 0

    monkeypatch.setattr(recovery, "recover_interrupted_imports", _recover)

    dramatiq.get_broker().emit_after("process_boot")

    assert booted == [True]


def test_dramatiq_gives_up_later_than_the_import_itself() -> None:
    # Dramatiq's default is 10 minutes and its interrupt is not an `Exception`:
    # the job would never be marked as failed.
    limit_ms = actors.process_shelf_import.options["time_limit"]
    assert limit_ms > actors.IMPORT_BUDGET_SECONDS * 1000


async def test_an_import_over_its_budget_is_marked_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from bibliohack.reading_history.application.ports import ClaimedImportJob

    failed: dict[str, str] = {}

    class Jobs:
        def __init__(self, _session: object) -> None: ...

        async def claim(self, _job_id: str) -> ClaimedImportJob:
            return ClaimedImportJob(user_id="u", csv_content="Book Id,Title\n1,Nada\n")

        async def mark_failed(self, job_id: str, error: str) -> None:
            failed[job_id] = error

    class NeverEndingImport:
        def __init__(self, **_: object) -> None: ...

        async def execute(self, *_: object, **__: object) -> None:
            await asyncio.sleep(60)

    @asynccontextmanager
    async def _session() -> AsyncIterator[None]:
        yield None

    monkeypatch.setattr(actors, "transactional_session", _session)
    monkeypatch.setattr(actors, "PostgresImportJobRepository", Jobs)
    monkeypatch.setattr(actors, "PostgresShelfRepository", lambda _session: None)
    monkeypatch.setattr(actors, "ImportShelf", NeverEndingImport)
    monkeypatch.setattr(actors, "IMPORT_BUDGET_SECONDS", 0.05)

    await actors.process_import_job("job-1")

    assert "tardado demasiado" in failed["job-1"]
