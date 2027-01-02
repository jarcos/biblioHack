"""GrantApiAccess — leave the API's database role exactly as the policy says.

The deploy runs it before it replaces the API and again after the migrations.
Repeating it is safe, and is also how the password is changed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from bibliohack.ops.domain.database_access import API_ACCESS

if TYPE_CHECKING:
    from bibliohack.ops.application.ports import AccessGranter
    from bibliohack.ops.domain.database_access import DatabaseAccess

# Compose writes the password into DATABASE_URL as it is, so nothing that a URL
# would read as its own syntax.
_URL_SAFE_PASSWORD = re.compile(r"[A-Za-z0-9_-]{16,}")


@dataclass(frozen=True, slots=True)
class GrantReport:
    access: DatabaseAccess
    missing: tuple[str, ...]

    @property
    def message(self) -> str:
        writable = len(self.access.writable_tables) - len(self.missing)
        pending = f"; not created yet: {', '.join(self.missing)}" if self.missing else ""
        return f"{self.access.role}: reads every table, writes {writable}{pending}"


class GrantApiAccess:
    def __init__(self, granter: AccessGranter) -> None:
        self._granter = granter

    async def execute(self, password: str) -> GrantReport:
        if not _URL_SAFE_PASSWORD.fullmatch(password):
            msg = "POSTGRES_API_PASSWORD needs 16 or more letters, digits, '-' or '_'"
            raise ValueError(msg)
        missing = await self._granter.grant(API_ACCESS, password=password)
        return GrantReport(access=API_ACCESS, missing=missing)
