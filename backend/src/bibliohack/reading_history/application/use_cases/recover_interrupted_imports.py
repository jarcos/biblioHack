"""RecoverInterruptedImports — give unfinished shelf imports back to the worker.

A job is left `running` when its worker dies halfway (every deploy recreates the
container), or `queued` when its message is lost with Redis. Nothing else looks
at either, and the web would poll them for ever. Starting one again is safe: the
shelf rows and the «done» mark are written in a single transaction, and entries
are upserted.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bibliohack.reading_history.application.ports import (
        ImportJobQueue,
        InterruptedImportJobs,
    )

# An import that takes the worker down with it would come back on every boot.
# Past a day it is marked as failed and the reader can upload the file again.
_MAX_AGE = timedelta(hours=24)


class RecoverInterruptedImports:
    def __init__(self, *, jobs: InterruptedImportJobs, queue: ImportJobQueue) -> None:
        self._jobs = jobs
        self._queue = queue

    async def execute(self) -> int:
        """Re-send every unfinished job; returns how many."""
        waiting = await self._jobs.requeue_interrupted(max_age=_MAX_AGE)
        for job_id in waiting:
            self._queue.enqueue(job_id)
        return len(waiting)
