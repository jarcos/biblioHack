"""GrantApiAccess: what the API's database role may write, and how it is asked for."""

from __future__ import annotations

import importlib

import pytest

from bibliohack.ops.application.use_cases.grant_api_access import GrantApiAccess
from bibliohack.ops.domain.database_access import API_ACCESS, DatabaseAccess
from bibliohack.shared.infrastructure.db import Base

PASSWORD = "0123456789abcdef0123456789abcdef"


class FakeGranter:
    def __init__(self, missing: tuple[str, ...] = ()) -> None:
        self.calls: list[tuple[DatabaseAccess, str]] = []
        self._missing = missing

    async def grant(self, access: DatabaseAccess, *, password: str) -> tuple[str, ...]:
        self.calls.append((access, password))
        return self._missing


async def test_it_grants_the_api_policy_with_the_password() -> None:
    granter = FakeGranter()

    report = await GrantApiAccess(granter).execute(PASSWORD)

    assert granter.calls == [(API_ACCESS, PASSWORD)]
    assert report.message == "bibliohack_api: reads every table, writes 8"


async def test_it_names_the_tables_that_a_pending_migration_has_yet_to_create() -> None:
    report = await GrantApiAccess(FakeGranter(missing=("import_jobs",))).execute(PASSWORD)

    assert report.message == (
        "bibliohack_api: reads every table, writes 7; not created yet: import_jobs"
    )


@pytest.mark.parametrize("password", ["", "short", "fifteen-chars-x"])
async def test_a_missing_or_weak_password_grants_nothing(password: str) -> None:
    granter = FakeGranter()

    with pytest.raises(ValueError, match="POSTGRES_API_PASSWORD") as error:
        await GrantApiAccess(granter).execute(password)

    assert granter.calls == []
    assert not password or password not in str(error.value)


@pytest.mark.parametrize(
    "password", ["with/slash-0123456789", "with@sign-0123456789", "with space 0123456789"]
)
async def test_a_password_that_would_break_the_connection_url_is_refused(password: str) -> None:
    # Compose puts it into DATABASE_URL as it is.
    with pytest.raises(ValueError, match="letters, digits"):
        await GrantApiAccess(FakeGranter()).execute(password)


def test_a_role_name_is_a_plain_identifier() -> None:
    with pytest.raises(ValueError, match="role"):
        DatabaseAccess(role='api"; DROP TABLE users', writable_tables=("users",))


def test_the_api_writes_exactly_the_tables_that_hold_readers_data() -> None:
    """A new table about readers has to enter the policy, or writing to it fails in production."""
    for context in ("catalog", "holdings", "identity", "reading_history", "recommendations"):
        importlib.import_module(f"bibliohack.{context}.infrastructure.postgres.models")

    readers = {
        table.name
        for table in Base.metadata.tables.values()
        if any(fk.column.table.name == "users" for fk in table.foreign_keys)
    } | {"users"}

    assert set(API_ACCESS.writable_tables) == readers
