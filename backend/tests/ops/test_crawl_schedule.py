"""The crawl schedule: maintenance pace, and alert windows that fit it.

The catalogue is complete since 2026-09-21 and the site has no visitors yet, so
the crawler runs at a maintenance pace (decided 2026-12-31). The alert windows
live in another file and are installed by hand: a window shorter than the gap
between two healthy runs is an alert that fires every day for nothing.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[3]
HOURS_PER_WEEK = 7 * 24
OPAC_LOCK_JOBS = ("discover_worker", "refresh", "canon_resolve", "shelf_resolve", "backlist")


def _expand(field: str, low: int, high: int) -> list[int]:
    """The values a crontab field matches (`*`, `*/n`, `a,b`, `a`)."""
    if field.startswith("*"):
        step = int(field.partition("/")[2] or 1)
        return list(range(low, high + 1, step))
    return [int(value) for value in field.split(",")]


def _schedule() -> dict[str, tuple[str, ...]]:
    lines = (REPO / "infra/crawler/crontab").read_text(encoding="utf-8").splitlines()
    entries = [line.split() for line in lines if line.strip() and not line.startswith("#")]
    return {entry[-1]: tuple(entry[:5]) for entry in entries}


SCHEDULE = _schedule()
ENV: dict[str, str] = yaml.safe_load(
    (REPO / "docker-compose.crawler.yml").read_text(encoding="utf-8")
)["services"]["crawler"]["environment"]


def _week_hours(job: str) -> list[float]:
    """When a weekly-or-more-frequent job starts, in hours since Sunday 00:00 UTC."""
    minute, hour, _day, _month, weekday = SCHEDULE[job]
    return sorted(
        d * 24 + h + m / 60
        for d in _expand(weekday, 0, 6)
        for h in _expand(hour, 0, 23)
        for m in _expand(minute, 0, 59)
    )


def _longest_gap(*jobs: str) -> float:
    starts = sorted(start for job in jobs for start in _week_hours(job))
    following = [*starts[1:], starts[0] + HOURS_PER_WEEK]
    return max(after - before for before, after in zip(starts, following, strict=True))


def _alert(name: str) -> dict[str, Any]:
    rules = yaml.safe_load(
        (REPO / "infra/monitoring/prometheus/bibliohack-alerts.yml").read_text(encoding="utf-8")
    )
    return next(rule for rule in rules["groups"][0]["rules"] if rule["alert"] == name)


@pytest.mark.parametrize(
    ("job", "runs_per_week"),
    [
        ("discover_worker", 7),
        ("refresh", 7),
        ("shelf_resolve", 7),
        ("covers", 7),
        ("embed", 7),
        ("relevance", 7),
        ("backlist", 1),
        ("canon_resolve", 1),
    ],
)
def test_each_job_runs_at_the_maintenance_pace(job: str, runs_per_week: int) -> None:
    assert len(_week_hours(job)) == runs_per_week


@pytest.mark.parametrize(
    ("knob", "value"),
    [
        ("REFRESH_MAX", "300"),
        ("SHELF_RESOLVE_MAX", "100"),
        ("CANON_RESOLVE_MAX", "150"),
        ("COVERS_MAX", "100"),
        ("EMBED_MAX", "500"),
    ],
)
def test_each_run_keeps_its_cap(knob: str, value: str) -> None:
    assert ENV[knob] == value


def test_the_opac_request_rate_is_untouched() -> None:
    assert ENV["CRAWL_RATE"] == "1.0"


def test_jobs_sharing_the_opac_lock_never_start_close_together() -> None:
    # They skip when the lock is busy, and a skipped weekly job loses a week.
    # The worker's budget is 6000 s plus 900 s of discovery: just under 2 h.
    starts = sorted(start for job in OPAC_LOCK_JOBS for start in _week_hours(job))
    following = [*starts[1:], starts[0] + HOURS_PER_WEEK]
    assert min(after - before for before, after in zip(starts, following, strict=True)) >= 2


def test_the_availability_alert_outlasts_two_missed_runs() -> None:
    match = re.search(r">\s*(\d+)\s*\*\s*3600", _alert("BiblioDisponibilidadSinActualizar")["expr"])
    assert match is not None
    assert int(match.group(1)) > 2 * _longest_gap("discover_worker", "refresh")


def test_the_embedding_alert_outlasts_the_gap_between_runs_and_a_stale_count() -> None:
    match = re.search(r"offset (\d+)h", _alert("BiblioVectoresParados")["expr"])
    assert match is not None
    recount_hours = 3  # RECOUNT_INTERVAL in publish_health_metrics
    assert int(match.group(1)) > _longest_gap("embed") + recount_hours
