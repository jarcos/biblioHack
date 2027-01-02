"""The API's database role, for the suites that drive what the API runs.

They connect as production does: with the owner's connection a missing grant
would only show up after a deploy.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from bibliohack.ops.application.use_cases.grant_api_access import GrantApiAccess
from bibliohack.ops.domain.database_access import API_ACCESS
from bibliohack.ops.infrastructure.postgres_access_granter import PostgresAccessGranter

if TYPE_CHECKING:
    from bibliohack.ops.application.use_cases.grant_api_access import GrantReport

API_PASSWORD = "test-only-0123456789abcdef"


def as_api(owner_url: str, *, password: str = API_PASSWORD) -> str:
    """`owner_url` with the API's role in place of the owner."""
    url = make_url(owner_url).set(username=API_ACCESS.role, password=password)
    return url.render_as_string(hide_password=False)


async def grant_api_access(owner_url: str, *, password: str = API_PASSWORD) -> GrantReport:
    """What the deploy does. `owner_url` is the asyncpg one."""
    engine = create_async_engine(owner_url)
    try:
        async with engine.begin() as connection:
            return await GrantApiAccess(PostgresAccessGranter(connection)).execute(password)
    finally:
        await engine.dispose()
