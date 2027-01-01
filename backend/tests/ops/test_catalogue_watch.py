"""The outside-in catalogue watch (infra/monitoring/uptime/, run by GitHub Actions).

From 2026-12-19 to 12-30 Postgres was down and nobody was told: hibernation
silences every `Biblio*` alert and /healthz answers «ok» without a database.
So the watch asks for what a visitor asks for, from outside the NAS, and tells
José once per outage (plus a daily reminder), not once per run.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "infra" / "monitoring" / "uptime" / "catalogue_watch.py"
WORKFLOW = REPO / ".github" / "workflows" / "catalogue-watch.yml"


def _load() -> Any:
    spec = importlib.util.spec_from_file_location("catalogue_watch", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


watch = _load()

NOW = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)
BROWSE = "/catalog/browse?limit=1"
SEARCH = "/catalog/search?q=quijote&limit=1"


class FakeSite:
    """A local HTTP server; `routes` maps a path to (status, body)."""

    def __init__(self) -> None:
        full = json.dumps({"total": 1_714_931, "items": [{"titn": 1}]})
        self.routes: dict[str, tuple[int, str]] = {
            "/": (200, "<html></html>"),
            BROWSE: (200, full),
            SEARCH: (200, json.dumps({"total": 2610, "items": [{"titn": 2}]})),
        }
        self.user_agents: set[str] = set()
        self.url = ""


@pytest.fixture
def site() -> Iterator[FakeSite]:
    fake = FakeSite()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            fake.user_agents.add(self.headers["User-Agent"])
            status, body = fake.routes.get(self.path, (404, ""))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *_: object) -> None: ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    yield fake
    server.shutdown()
    server.server_close()


# ── probe ──────────────────────────────────────────────────────


def test_a_serving_catalogue_has_no_problems(site: FakeSite) -> None:
    assert watch.probe(site.url) == []
    # Cloudflare rejects the default Python-urllib agent
    assert all("urllib" not in agent.lower() for agent in site.user_agents)


def test_the_december_outage_is_a_problem_even_if_healthz_is_ok(site: FakeSite) -> None:
    site.routes["/healthz"] = (200, '{"status":"ok"}')
    site.routes[BROWSE] = (500, "")
    site.routes[SEARCH] = (500, "")

    problems = watch.probe(site.url)

    assert len(problems) == 2
    assert all("500" in problem for problem in problems)


def test_an_empty_database_is_a_problem(site: FakeSite) -> None:
    # 2026-08-26: every endpoint said 200 over a freshly initialised database.
    site.routes[BROWSE] = (200, json.dumps({"total": 0, "items": []}))

    assert "0" in watch.probe(site.url)[0]


def test_search_without_results_is_a_problem(site: FakeSite) -> None:
    site.routes[SEARCH] = (200, json.dumps({"total": 0, "items": []}))

    assert len(watch.probe(site.url)) == 1


@pytest.mark.parametrize("body", ["<html>tunnel fallback</html>", "[]", '{"total": null}'])
def test_an_unexpected_body_is_a_problem_not_a_crash(site: FakeSite, body: str) -> None:
    site.routes[BROWSE] = (200, body)

    assert len(watch.probe(site.url)) == 1


def test_a_dead_frontend_is_a_problem(site: FakeSite) -> None:
    site.routes["/"] = (502, "")

    assert "502" in watch.probe(site.url)[0]


def test_an_unreachable_host_is_a_problem() -> None:
    assert len(watch.probe("http://127.0.0.1:1")) == 3


def test_a_blip_is_retried_before_it_counts() -> None:
    answers = [["down"], ["down"], []]
    waits: list[float] = []

    problems = watch.probe_until_healthy(
        lambda: answers.pop(0), attempts=4, delay=120, sleep=waits.append
    )

    assert problems == []
    assert waits == [120, 120]


def test_a_lasting_failure_survives_the_retries() -> None:
    waits: list[float] = []

    problems = watch.probe_until_healthy(
        lambda: ["down"], attempts=4, delay=120, sleep=waits.append
    )

    assert problems == ["down"]
    # a cold start answers 503 for ~5 min (2026-12-30): outlast it
    assert sum(waits) >= 360


# ── gate ───────────────────────────────────────────────────────


def test_the_deploy_gate_passes_on_a_serving_catalogue(site: FakeSite) -> None:
    assert watch.gate(site.url, sleep=lambda _: None) == 0


def test_the_deploy_gate_fails_without_a_database_and_opens_no_issue(
    site: FakeSite, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.routes[BROWSE] = (500, "")
    monkeypatch.setattr(watch, "gh", lambda _args: pytest.fail("the gate must not touch issues"))
    waits: list[float] = []

    assert watch.gate(site.url, sleep=waits.append) == 1
    assert sum(waits) >= 360  # outlasts a cold start


# ── decide ─────────────────────────────────────────────────────


def _outage(age: timedelta) -> Any:
    return watch.Outage(number=7, updated_at=NOW - age)


@pytest.mark.parametrize(
    ("problems", "outage", "expected"),
    [
        ([], None, "nothing"),
        (["x"], None, "open"),
        (["x"], _outage(timedelta(hours=1)), "nothing"),
        (["x"], _outage(timedelta(hours=24)), "remind"),
        ([], _outage(timedelta(hours=1)), "close"),
    ],
)
def test_one_notice_per_outage_and_a_daily_reminder(
    problems: list[str], outage: Any, expected: str
) -> None:
    assert watch.decide(problems, outage, NOW).value == expected


# ── run ────────────────────────────────────────────────────────


class FakeIssues:
    def __init__(self, outage: Any = None) -> None:
        self.outage = outage
        self.calls: list[tuple[str, str]] = []

    def current(self) -> Any:
        return self.outage

    def open(self, body: str) -> None:
        self.calls.append(("open", body))

    def remind(self, number: int, body: str) -> None:
        self.calls.append((f"remind {number}", body))

    def close(self, number: int, body: str) -> None:
        self.calls.append((f"close {number}", body))


def test_a_new_outage_opens_an_issue_and_fails_the_run() -> None:
    # The red run is the second channel: GitHub mails it on its own.
    issues = FakeIssues()

    assert watch.run(["/catalog/browse: HTTP 500"], issues, NOW) == 1
    assert issues.calls[0][0] == "open"
    assert "/catalog/browse: HTTP 500" in issues.calls[0][1]


def test_a_known_outage_stays_quiet_until_the_reminder() -> None:
    fresh, stale = FakeIssues(_outage(timedelta(hours=2))), FakeIssues(_outage(timedelta(days=1)))

    assert watch.run(["x"], fresh, NOW) == 0
    assert fresh.calls == []
    assert watch.run(["x"], stale, NOW) == 1
    assert stale.calls[0][0] == "remind 7"


def test_recovery_closes_the_issue() -> None:
    issues = FakeIssues(_outage(timedelta(hours=2)))

    assert watch.run([], issues, NOW) == 0
    assert issues.calls[0][0] == "close 7"


def test_a_healthy_catalogue_touches_nothing() -> None:
    issues = FakeIssues()

    assert watch.run([], issues, NOW) == 0
    assert issues.calls == []


# ── GitHub adapter ─────────────────────────────────────────────


class FakeGh:
    def __init__(self, listing: str = "[]") -> None:
        self.listing = listing
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str]) -> str:
        self.calls.append(args)
        return self.listing if args[:2] == ["issue", "list"] else ""


def test_the_open_outage_is_read_from_its_label() -> None:
    gh = FakeGh('[{"number": 7, "updatedAt": "2026-12-30T20:00:00Z"}]')

    outage = watch.GitHubIssues("jarcos", gh).current()

    assert outage == watch.Outage(7, datetime(2026, 12, 30, 20, 0, tzinfo=UTC))
    assert watch.LABEL in gh.calls[0]
    assert watch.GitHubIssues("jarcos", FakeGh()).current() is None


def test_opening_assigns_the_owner_so_github_mails_them() -> None:
    gh = FakeGh()

    watch.GitHubIssues("jarcos", gh).open("body")

    assert gh.calls[0][:3] == ["label", "create", watch.LABEL]
    create = gh.calls[1]
    assert create[:2] == ["issue", "create"]
    assert create[create.index("--assignee") + 1] == "jarcos"
    assert create[create.index("--label") + 1] == watch.LABEL


def test_reminding_and_closing_comment_on_the_same_issue() -> None:
    gh = FakeGh()
    issues = watch.GitHubIssues("jarcos", gh)

    issues.remind(7, "still down")
    issues.close(7, "back")

    assert gh.calls == [
        ["issue", "comment", "7", "--body", "still down"],
        ["issue", "close", "7", "--comment", "back"],
    ]


def test_a_failing_gh_is_an_error_not_a_silent_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object, **__: object) -> None:
        raise subprocess.CalledProcessError(1, "gh")

    monkeypatch.setattr(watch.subprocess, "run", boom)

    with pytest.raises(subprocess.CalledProcessError):
        watch.gh(["issue", "list"])


def test_main_wires_the_environment(site: FakeSite, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="[]")

    monkeypatch.setattr(watch.subprocess, "run", fake_run)
    monkeypatch.setenv("BASE_URL", f"{site.url}/")
    monkeypatch.setenv("NOTIFY", "jarcos")

    assert watch.main() == 0
    assert [args[:3] for args in seen] == [["gh", "issue", "list"]]


# ── workflow ───────────────────────────────────────────────────


def _workflow() -> dict[Any, Any]:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_workflow_watches_every_half_hour_off_the_busy_minute() -> None:
    crons = [entry["cron"] for entry in _workflow()[True]["schedule"]]  # YAML 1.1: `on` is True

    assert "7,37 * * * *" in crons
    # GitHub delays or drops runs scheduled at the start of the hour
    assert all("0" not in cron.split()[0].split(",") for cron in crons)


def test_the_workflow_keeps_itself_enabled_during_a_long_pause() -> None:
    # GitHub disables schedules after 60 days without repository activity,
    # which is what a hibernated project looks like.
    workflow = _workflow()
    job = workflow["jobs"]["keepalive"]

    weekly = next(e["cron"] for e in workflow[True]["schedule"] if e["cron"] != "7,37 * * * *")
    assert weekly in job["if"]
    assert weekly in workflow["jobs"]["watch"]["if"]
    assert job["permissions"] == {"actions": "write"}
    assert "catalogue-watch.yml/enable" in job["steps"][0]["run"]


def test_the_workflow_runs_the_script_with_the_least_permissions() -> None:
    workflow = _workflow()
    job = workflow["jobs"]["watch"]

    assert workflow["permissions"] == {}
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    assert str(SCRIPT.relative_to(REPO)) in job["steps"][-1]["run"]
    # inputs reach the shell through env, never interpolated into the command
    assert "${{" not in job["steps"][-1]["run"]
