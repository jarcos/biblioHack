"""The deploy job and the Redis it deploys keep what they are trusted with."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[3]
CI: dict[str, Any] = yaml.safe_load((REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
PROD = yaml.safe_load((REPO / "docker-compose.prod.yml").read_text(encoding="utf-8"))["services"]


def test_a_second_push_never_cancels_a_deploy_halfway() -> None:
    # The workflow-level group covers the deploy job too. Cancelling it in the
    # middle of a migration is how 2026-12-12 left a half-built index.
    assert CI["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
    assert CI["jobs"]["deploy"]["concurrency"]["cancel-in-progress"] is False


def test_the_deploy_is_green_only_if_the_catalogue_serves() -> None:
    # /healthz said «ok» through eleven days without a database.
    gate = CI["jobs"]["deploy"]["steps"][-1]["run"]
    assert "catalogue_watch.py --gate" in gate


def test_redis_never_evicts_a_queued_import() -> None:
    # Dramatiq's messages have no expiry; sessions and rate limits do. Only a
    # `volatile-*` policy leaves the queue alone, and `-ttl` drops the
    # short-lived counters before the 30-day sessions.
    command = PROD["redis"]["command"]
    assert command[command.index("--maxmemory-policy") + 1] == "volatile-ttl"
