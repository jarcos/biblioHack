"""HTTP mapping for database failures the API can name.

Only one so far: a statement Postgres cancelled because it outran the API's
`statement_timeout` (SQLSTATE 57014). That is not a bug in the request: it
asked for more than the API will compute in one go, so it answers 503 with
advice instead of a bare 500. Every other database error is re-raised and
reaches the server-error middleware (500 + logged traceback) as before.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError

if TYPE_CHECKING:
    from fastapi import FastAPI, Request

_QUERY_CANCELED = "57014"

TIMEOUT_DETAIL = "La consulta ha tardado demasiado. Prueba a acotar la búsqueda."


def _sqlstate(error: DBAPIError) -> str | None:
    """The SQLSTATE of the driver error under `error`, whichever driver raised it."""
    for source in (error.orig, getattr(error.orig, "__cause__", None)):
        code = getattr(source, "sqlstate", None) or getattr(source, "pgcode", None)
        if isinstance(code, str):
            return code
    return None


async def _database_error(_request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, DBAPIError) and _sqlstate(error) == _QUERY_CANCELED:
        return JSONResponse(status_code=503, content={"detail": TIMEOUT_DETAIL})
    raise error


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(DBAPIError, _database_error)
