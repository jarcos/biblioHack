"""Who gets which database credentials in production, and the order of a deploy."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from bibliohack.ops.domain.database_access import API_ACCESS

REPO = Path(__file__).resolve().parents[3]
PROD: dict[str, dict[str, Any]] = yaml.safe_load(
    (REPO / "docker-compose.prod.yml").read_text(encoding="utf-8")
)["services"]
CI = (REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
MIGRATE = (REPO / "infra/deploy/migrate.sh").read_text(encoding="utf-8")
WAKE = (REPO / "infra/deploy/wake.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("service", ["api", "import-worker"])
def test_what_readers_reach_never_holds_the_owners_password(service: str) -> None:
    env = PROD[service]["environment"]

    assert f"://{API_ACCESS.role}:${{POSTGRES_API_PASSWORD:?" in env["DATABASE_URL"]
    assert "DATABASE_URL_SYNC" not in env
    assert "POSTGRES_PASSWORD" not in str(PROD[service])


def test_the_owners_credentials_live_in_a_service_that_only_runs_on_demand() -> None:
    admin = PROD["db-admin"]

    assert admin["profiles"] == ["admin"]
    assert admin["restart"] == "no"
    # The very image of the api: never a stale copy of the migrations.
    assert admin["image"] == PROD["api"]["image"]
    assert "build" not in admin
    assert "${POSTGRES_PASSWORD}" in admin["environment"]["DATABASE_URL_SYNC"]


def test_the_deploy_creates_the_role_before_it_replaces_the_api() -> None:
    # If it fails, the api that was running keeps running.
    order = [CI.index(s) for s in ("$DC build", "grant-api-access", "$DC up -d", 'migrate.sh"')]
    assert order == sorted(order)


def test_what_needs_the_owner_goes_through_db_admin() -> None:
    for script in (MIGRATE, WAKE):
        for line in script.splitlines():
            if line.lstrip().startswith("#"):
                continue
            if any(c in line for c in ("ops migrate", "ops prewarm", "ops grant-api-access")):
                assert "db-admin" in line or "$ADMIN" in line, line


def test_tables_of_a_migration_get_their_grants_in_the_same_deploy() -> None:
    assert MIGRATE.index("--phase blocking") < MIGRATE.index("ops grant-api-access")
