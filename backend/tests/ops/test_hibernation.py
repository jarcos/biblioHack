"""Hibernation: the compose overlay and the two scripts that apply it.

The overlay must bound every service (a service with no `mem_limit` is the one
that eats the NAS while the project is paused), keep only what serves the web
alive, and never invent services. The scripts must be idempotent plans: with
`--dry-run` they print the steps in order and change nothing.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
DEPLOY = REPO / "infra" / "deploy"
KEEP_ALIVE = {"postgres", "redis", "api", "frontend"}


def _services(name: str) -> dict[str, dict[str, Any]]:
    return yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]


PROD = _services("docker-compose.prod.yml")
CRAWLER = _services("docker-compose.crawler.yml")
HIBERNATE = _services("docker-compose.hibernate.yml")


@pytest.mark.parametrize("service", sorted(PROD))
def test_prod_compose_bounds_the_memory_of_every_service(service: str) -> None:
    assert PROD[service].get("mem_limit"), f"{service} has no mem_limit in docker-compose.prod.yml"


@pytest.mark.parametrize("service", sorted(CRAWLER))
def test_crawler_compose_bounds_the_memory_of_every_service(service: str) -> None:
    assert CRAWLER[service].get("mem_limit")


@pytest.mark.parametrize("service", sorted(PROD))
def test_hibernation_defines_limits_for_every_service(service: str) -> None:
    assert service in HIBERNATE, f"{service} is missing from docker-compose.hibernate.yml"
    assert HIBERNATE[service].get("mem_limit")


def test_hibernation_invents_no_services() -> None:
    assert set(HIBERNATE) <= set(PROD)


def test_hibernation_never_uses_cpus_quota() -> None:
    # The NAS's 4.4 kernel has no CFS quota: `cpus:` fails at container create.
    for compose in (PROD, CRAWLER, HIBERNATE):
        assert all("cpus" not in svc for svc in compose.values())


def test_only_what_serves_the_web_stays_alive() -> None:
    parked = {name for name, svc in HIBERNATE.items() if svc.get("restart") == "no"}
    assert parked == set(PROD) - KEEP_ALIVE
    for name in parked:
        assert HIBERNATE[name]["profiles"], f"{name} must be profile-gated so `up` skips it"
    for name in KEEP_ALIVE:
        assert PROD[name]["restart"] == "unless-stopped"
        assert HIBERNATE[name].get("restart", "unless-stopped") == "unless-stopped"


def _pg_setting(command: list[str], key: str) -> str:
    return next(c.split("=", 1)[1] for c in command if c.startswith(f"{key}="))


def test_hibernated_postgres_is_smaller_than_the_awake_one() -> None:
    awake, asleep = PROD["postgres"]["command"], HIBERNATE["postgres"]["command"]

    assert _pg_setting(asleep, "shared_buffers") == "1GB"
    assert _pg_setting(awake, "shared_buffers") == "6GB"
    assert int(_pg_setting(asleep, "max_connections")) < 100
    # prewarm must keep working, or waking is slower than it has to be
    assert "pg_prewarm" in _pg_setting(asleep, "shared_preload_libraries")


def test_hibernated_api_is_frozen_and_calls_no_paid_service() -> None:
    env = HIBERNATE["api"]["environment"]

    assert "FROZEN_SINCE" in env
    assert env["SEMANTIC_SEARCH_ENABLED"] == "false"
    # the awake compose must NOT set them: waking is just dropping the overlay
    assert "FROZEN_SINCE" not in PROD["api"]["environment"]
    assert "SEMANTIC_SEARCH_ENABLED" not in PROD["api"]["environment"]


# ── scripts ────────────────────────────────────────────────────


def _dry_run(script: str, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "PROJECT_DIR": str(tmp_path)}
    return subprocess.run(
        ["sh", str(DEPLOY / script), "--dry-run", *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _steps(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("STEP ")]


def test_hibernate_dry_run_plans_every_step_in_order_and_changes_nothing(tmp_path: Path) -> None:
    result = _dry_run("hibernate.sh", tmp_path, "--since", "2026-12-20")

    assert result.returncode == 0, result.stderr
    steps = "\n".join(_steps(result.stdout))
    order = ["measure", "backup", "crawler", "postgres-clean", "silence", "park", "apply", "verify"]
    positions = [steps.index(name) for name in order]
    assert positions == sorted(positions)
    assert not (tmp_path / ".hibernating").exists()
    assert "dry-run" in result.stdout


def test_hibernate_dry_run_never_executes_docker(tmp_path: Path) -> None:
    fake = tmp_path / "docker"
    fake.write_text(f"#!/bin/sh\necho called >> {tmp_path}/docker.log\n")
    fake.chmod(0o755)
    env = {"PATH": os.environ["PATH"], "PROJECT_DIR": str(tmp_path), "DOCKER": str(fake)}

    subprocess.run(
        ["sh", str(DEPLOY / "hibernate.sh"), "--dry-run", "--since", "2026-12-20"],
        cwd=tmp_path,
        env=env,
        check=True,
        capture_output=True,
    )

    assert not (tmp_path / "docker.log").exists()


def test_hibernate_rejects_a_bad_date(tmp_path: Path) -> None:
    result = _dry_run("hibernate.sh", tmp_path, "--since", "20/12/2026")

    assert result.returncode != 0
    assert "YYYY-MM-DD" in result.stderr


def test_wake_dry_run_plans_every_step_in_order_and_changes_nothing(tmp_path: Path) -> None:
    (tmp_path / ".hibernating").write_text("2026-12-20\n")

    result = _dry_run("wake.sh", tmp_path)

    assert result.returncode == 0, result.stderr
    steps = "\n".join(_steps(result.stdout))
    order = [
        "restore",
        "schema",
        "migrate",
        "warm",
        "crawler",
        "unsilence",
        "verify",
    ]
    positions = [steps.index(name) for name in order]
    assert positions == sorted(positions)
    assert (tmp_path / ".hibernating").exists(), "dry-run must not lift the marker"


def test_compose_helper_adds_the_overlay_only_while_hibernating(tmp_path: Path) -> None:
    def dc() -> str:
        out = subprocess.run(
            ["sh", "-c", f'. {DEPLOY}/compose.sh; echo "$DC|${{FROZEN_SINCE:-}}"'],
            cwd=tmp_path,
            env={"PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip()

    awake = dc()
    assert "docker-compose.hibernate.yml" not in awake
    assert awake.endswith("|")

    (tmp_path / ".hibernating").write_text("2026-12-20\n")
    asleep = dc()
    assert "-f docker-compose.hibernate.yml" in asleep
    assert asleep.endswith("|2026-12-20")


def test_ci_deploy_goes_through_the_compose_helper() -> None:
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "infra/deploy/compose.sh" in ci
    assert "compose.sh" in (DEPLOY / "migrate.sh").read_text(encoding="utf-8")
