"""What the public side of the system may do in the database.

The API and the import worker run what readers send. Their role owns nothing:
it reads every table and writes only the readers' own data, so a flaw in them
can't drop a table or touch the catalogue. Migrations, the crawler and the
backups keep using the owner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_IDENTIFIER = re.compile(r"[a-z_][a-z0-9_]{0,62}")


@dataclass(frozen=True, slots=True)
class DatabaseAccess:
    """A role that reads every table and writes to a few."""

    role: str
    writable_tables: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in (self.role, *self.writable_tables):
            if not _IDENTIFIER.fullmatch(name):
                msg = f"not a plain role or table name: {name!r}"
                raise ValueError(msg)


API_ACCESS = DatabaseAccess(
    role="bibliohack_api",
    # Every table about readers, and no other (a test derives the list).
    writable_tables=(
        "users",
        "email_verification_tokens",
        "password_reset_tokens",
        "user_followed_branches",
        "shelf_entries",
        "import_jobs",
        "recommendations",
        "recommendation_feedback",
    ),
)
