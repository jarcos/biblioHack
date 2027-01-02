"""Postgres adapter for `AccessGranter`. Connects as the owner of the database.

Everything happens in the caller's transaction, so whoever is connected with the
role never sees it half granted.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

    from bibliohack.ops.domain.database_access import DatabaseAccess

_ROLE_EXISTS = text("SELECT 1 FROM pg_roles WHERE rolname = :role")
_TABLE = text("SELECT to_regclass('public.' || quote_ident(:table))")
# ALTER ROLE takes no parameters: Postgres itself quotes the password.
_SET_PASSWORD = text(
    "SELECT format('ALTER ROLE %I PASSWORD %L', CAST(:role AS text), CAST(:password AS text))"
)
_ATTRIBUTES = "LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"


class PostgresAccessGranter:
    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def grant(self, access: DatabaseAccess, *, password: str) -> tuple[str, ...]:
        # Safe to interpolate: DatabaseAccess only admits plain identifiers.
        role = access.role
        if (await self._connection.execute(_ROLE_EXISTS, {"role": role})).scalar() is None:
            await self._run(f"CREATE ROLE {role}")
        await self._run(f"ALTER ROLE {role} {_ATTRIBUTES}")
        await self._set_password(role, password)

        await self._run("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        await self._run(f"GRANT USAGE ON SCHEMA public TO {role}")
        # From zero, so that a table taken off the policy loses its rights.
        await self._run(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}")
        await self._run(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {role}")
        # What later migrations create.
        await self._run(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {role}"
        )
        missing = []
        for table in access.writable_tables:
            if (await self._connection.execute(_TABLE, {"table": table})).scalar() is None:
                missing.append(table)
            else:
                await self._run(f"GRANT INSERT, UPDATE, DELETE ON public.{table} TO {role}")
        return tuple(missing)

    async def _set_password(self, role: str, password: str) -> None:
        try:
            statement = await self._connection.execute(
                _SET_PASSWORD, {"role": role, "password": password}
            )
            await self._run(str(statement.scalar_one()))
        except DBAPIError as error:
            # SQLAlchemy's message quotes the statement, and the deploy's log is public.
            msg = f"could not set the password of {role}: {type(error.orig).__name__}"
            raise RuntimeError(msg) from None

    async def _run(self, statement: str) -> None:
        await self._connection.exec_driver_sql(statement)
