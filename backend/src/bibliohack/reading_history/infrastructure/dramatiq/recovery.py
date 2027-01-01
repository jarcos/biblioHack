"""Recover unfinished imports when the worker process boots.

There is one worker process, so at boot no import can be running: whatever the
table says is `running` was interrupted. A job sent twice is harmless, because
only one message can claim it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog
from dramatiq import Middleware

from bibliohack.reading_history.application.use_cases.recover_interrupted_imports import (
    RecoverInterruptedImports,
)
from bibliohack.reading_history.infrastructure.dramatiq.queue import DramatiqImportJobQueue
from bibliohack.reading_history.infrastructure.postgres.import_job_repository import (
    PostgresImportJobRepository,
)
from bibliohack.shared.infrastructure import transactional_session

if TYPE_CHECKING:
    from dramatiq import Broker


async def recover_interrupted_imports() -> int:
    async with transactional_session() as session:
        return await RecoverInterruptedImports(
            jobs=PostgresImportJobRepository(session), queue=DramatiqImportJobQueue()
        ).execute()


class RecoverImportsOnBoot(Middleware):
    """Dramatiq logs a failure here and boots the worker all the same."""

    def after_process_boot(self, broker: Broker) -> None:
        del broker
        recovered = asyncio.run(recover_interrupted_imports())
        structlog.get_logger().info("shelf_import.recovered", jobs=recovered)
