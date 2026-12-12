"""Only a cancelled statement becomes a 503; any other database error stays a 500."""

from __future__ import annotations

from typing import NoReturn

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import DBAPIError

from bibliohack.interfaces.http.errors import TIMEOUT_DETAIL, _sqlstate, register_error_handlers


class _DriverError(Exception):
    def __init__(self, *, sqlstate: str | None = None, pgcode: str | None = None) -> None:
        super().__init__("driver error")
        self.sqlstate = sqlstate
        self.pgcode = pgcode


def _wrapped(orig: BaseException) -> DBAPIError:
    return DBAPIError("SELECT 1", {}, orig)  # type: ignore[arg-type]


def test_sqlstate_from_an_asyncpg_style_error() -> None:
    assert _sqlstate(_wrapped(_DriverError(sqlstate="57014"))) == "57014"


def test_sqlstate_from_a_psycopg_style_error() -> None:
    assert _sqlstate(_wrapped(_DriverError(pgcode="57014"))) == "57014"


def test_sqlstate_from_the_cause_of_an_adapted_error() -> None:
    adapted = Exception("adapted")
    adapted.__cause__ = _DriverError(sqlstate="57014")
    assert _sqlstate(_wrapped(adapted)) == "57014"


def test_no_sqlstate_when_the_driver_gives_none() -> None:
    assert _sqlstate(_wrapped(Exception("opaque"))) is None


def _app_raising(error: DBAPIError) -> FastAPI:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom", response_model=None)
    async def _boom() -> NoReturn:
        raise error

    return app


async def _get(app: FastAPI) -> tuple[int, str]:
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/boom")
    return r.status_code, r.text


async def test_a_cancelled_statement_answers_503() -> None:
    status, body = await _get(_app_raising(_wrapped(_DriverError(sqlstate="57014"))))
    assert status == 503
    assert TIMEOUT_DETAIL in body


@pytest.mark.parametrize("orig", [_DriverError(sqlstate="23505"), Exception("opaque")])
async def test_any_other_database_error_stays_a_500(orig: BaseException) -> None:
    status, _ = await _get(_app_raising(_wrapped(orig)))
    assert status == 500
