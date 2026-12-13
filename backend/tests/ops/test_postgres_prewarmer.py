"""The prewarmer loads into Postgres's own cache, not only the OS's.

Measured 2026-12-13: an SMB copy on the NAS pushed the vector index out of the
OS page cache within minutes of the deploy, and every new semantic search read
~4,000 blocks from the HDDs (5-12 s). Blocks in shared_buffers stay there.
"""

from __future__ import annotations

from typing import Any

import pytest

from bibliohack.ops.infrastructure.postgres_prewarmer import PostgresPrewarmer


class _Result:
    def __init__(self, value: object) -> None:
        self._value = value

    def scalar(self) -> object:
        return self._value


class _Session:
    """Answers the existence check with `oid` and the prewarm with 42 blocks."""

    def __init__(self, oid: object = 12345) -> None:
        self.oid = oid
        self.statements: list[str] = []

    async def execute(self, statement: Any, params: dict[str, object]) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        return _Result(
            self.oid if "to_regclass(:relation)" in sql and "pg_prewarm" not in sql else 42
        )


async def test_the_relation_goes_into_shared_buffers() -> None:
    session = _Session()
    assert await PostgresPrewarmer(session).prewarm("ix_bibrec_embedding_hnsw_half") == 42  # type: ignore[arg-type]
    assert "'buffer'" in session.statements[-1]


async def test_a_missing_relation_is_never_prewarmed() -> None:
    session = _Session(oid=None)
    with pytest.raises(LookupError):
        await PostgresPrewarmer(session).prewarm("nope")  # type: ignore[arg-type]
    assert not any("pg_prewarm" in s for s in session.statements)
