"""A failure to set the password must not print it: the deploy's log is public."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy.exc import ProgrammingError

from bibliohack.ops.domain.database_access import API_ACCESS
from bibliohack.ops.infrastructure.postgres_access_granter import PostgresAccessGranter

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

SECRET = "super-secret-0123456789"


class _Result:
    def scalar(self) -> int:
        return 1

    def scalar_one(self) -> str:
        return f"ALTER ROLE bibliohack_api PASSWORD '{SECRET}'"


class _ConnectionThatRejectsPasswords:
    async def execute(self, *_args: object) -> _Result:
        return _Result()

    async def exec_driver_sql(self, statement: str) -> None:
        if "PASSWORD" in statement:
            raise ProgrammingError(statement, None, Exception("denied"))


async def test_the_password_is_not_in_the_error() -> None:
    granter = PostgresAccessGranter(cast("AsyncConnection", _ConnectionThatRejectsPasswords()))

    with pytest.raises(RuntimeError, match="password of bibliohack_api") as error:
        await granter.grant(API_ACCESS, password=SECRET)

    assert SECRET not in str(error.value)
    # Nor in the chained error a traceback would print.
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__
