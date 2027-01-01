"""Watch the public catalogue from outside the NAS and tell José when it is down.

Run by .github/workflows/catalogue-watch.yml every half hour, and with `--gate`
by the deploy job of ci.yml as its last step. Standard library only, plus the `gh` CLI that GitHub's runners ship with.

Why outside: from 2026-12-19 to 12-30 Postgres was down and nothing said so.
The Prometheus alerts live on the NAS and hibernation silences them; /healthz
answers «ok» without a database. This asks for what a visitor asks for, and
needs neither the NAS nor its monitoring to be alive.

State is one GitHub issue per outage, labelled `catalogue-down`: opened when
the outage starts, commented once a day while it lasts, closed on recovery.
Being assigned to it is what makes GitHub mail its owner.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable

LABEL = "catalogue-down"
TITLE = "El catálogo de biblioHack no responde"
USER_AGENT = "bibliohack-catalogue-watch"
# Rows, not status codes: on 2026-08-26 every endpoint said 200 over an empty
# database. The mirror holds 1.7M records and only grows.
MIN_RECORDS = 1_000_000
REQUEST_TIMEOUT = 30.0
# A cold start answers 503 for about five minutes; four tries span six.
ATTEMPTS = 4
RETRY_DELAY = 120.0
REMIND_EVERY = timedelta(hours=24)


# ── probe ──────────────────────────────────────────────────────


def _get(url: str) -> tuple[bytes, str | None]:
    """Body and, when the request failed, why."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:  # noqa: S310
            return response.read(), None
    except urllib.error.HTTPError as error:
        return b"", f"HTTP {error.code}"
    except OSError as error:
        return b"", f"sin respuesta ({type(error).__name__})"


def _records_problem(body: bytes, minimum: int) -> str | None:
    try:
        payload: Any = json.loads(body)
        total, items = int(payload["total"]), payload["items"]
    except (ValueError, TypeError, KeyError):
        return "la respuesta no es la del catálogo"
    if total < minimum or not items:
        return f"devuelve {total} registros (mínimo esperado: {minimum})"
    return None


def probe(base_url: str) -> list[str]:
    """What a visitor would find broken; empty when the catalogue is serving."""
    checks: list[tuple[str, int | None]] = [
        ("/", None),
        ("/catalog/browse?limit=1", MIN_RECORDS),
        ("/catalog/search?q=quijote&limit=1", 1),
    ]
    problems = []
    for path, minimum in checks:
        body, problem = _get(base_url + path)
        if problem is None and minimum is not None:
            problem = _records_problem(body, minimum)
        if problem is not None:
            problems.append(f"{path}: {problem}")
    return problems


def probe_until_healthy(
    check: Callable[[], list[str]],
    *,
    attempts: int = ATTEMPTS,
    delay: float = RETRY_DELAY,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Only a failure that outlasts every retry counts."""
    problems = check()
    for _ in range(attempts - 1):
        if not problems:
            break
        sleep(delay)
        problems = check()
    return problems


# ── decide ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Outage:
    """The open issue of an outage already reported."""

    number: int
    updated_at: datetime


class Action(Enum):
    NOTHING = "nothing"
    OPEN = "open"
    REMIND = "remind"
    CLOSE = "close"


def decide(problems: list[str], outage: Outage | None, now: datetime) -> Action:
    if not problems:
        return Action.CLOSE if outage else Action.NOTHING
    if outage is None:
        return Action.OPEN
    return Action.REMIND if now - outage.updated_at >= REMIND_EVERY else Action.NOTHING


# ── notify ─────────────────────────────────────────────────────


class Issues(Protocol):
    def current(self) -> Outage | None: ...
    def open(self, body: str) -> None: ...
    def remind(self, number: int, body: str) -> None: ...
    def close(self, number: int, body: str) -> None: ...


def gh(args: list[str]) -> str:
    command = ["gh", *args]
    done = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)  # noqa: S603
    return done.stdout


class GitHubIssues:
    def __init__(self, assignee: str, run_gh: Callable[[list[str]], str] = gh) -> None:
        self._assignee = assignee
        self._gh = run_gh

    def current(self) -> Outage | None:
        listing = self._gh(
            ["issue", "list", "--label", LABEL, "--state", "open", "--json", "number,updatedAt"]
        )
        found = json.loads(listing)
        if not found:
            return None
        return Outage(found[0]["number"], datetime.fromisoformat(found[0]["updatedAt"]))

    def open(self, body: str) -> None:
        self._gh(["label", "create", LABEL, "--color", "B60205", "--force"])
        routing = ["--label", LABEL, "--assignee", self._assignee]
        self._gh(["issue", "create", "--title", TITLE, "--body", body, *routing])

    def remind(self, number: int, body: str) -> None:
        self._gh(["issue", "comment", str(number), "--body", body])

    def close(self, number: int, body: str) -> None:
        self._gh(["issue", "close", str(number), "--comment", body])


def _report(problems: list[str]) -> str:
    listed = "\n".join(f"- `{problem}`" for problem in problems)
    return (
        f"Comprobado desde fuera, con reintentos durante varios minutos:\n\n{listed}\n\n"
        "Por dónde empezar: `docs/operations/production.md`, «When something is down». "
        "Este aviso se cierra solo cuando el catálogo vuelva a responder."
    )


def run(problems: list[str], issues: Issues, now: datetime) -> int:
    """Act on the probe; non-zero exactly when José is being told something is down.

    GitHub also mails a failed scheduled run, so the exit code is a second
    channel. A known outage exits 0 between reminders: 48 red runs a day would
    teach anyone to ignore them.
    """
    outage = issues.current()
    action = decide(problems, outage, now)
    print(f"problems: {problems or 'none'} · open outage: {outage} · action: {action.value}")
    if action is Action.OPEN:
        issues.open(_report(problems))
        return 1
    if outage is not None and action is Action.REMIND:
        issues.remind(outage.number, f"Sigue caído.\n\n{_report(problems)}")
        return 1
    if outage is not None and action is Action.CLOSE:
        issues.close(outage.number, "El catálogo vuelve a responder.")
    return 0


def gate(base_url: str, sleep: Callable[[float], None] = time.sleep) -> int:
    """The last step of a deploy: same probe, no issue, and the exit code decides.

    It asks more often than the watch, over the same six minutes: someone is
    waiting, and a warm deploy answers at once.
    """
    problems = probe_until_healthy(lambda: probe(base_url), attempts=13, delay=30.0, sleep=sleep)
    print("\n".join(problems) if problems else "the catalogue is serving")
    return 1 if problems else 0


def main() -> int:
    base_url = os.environ["BASE_URL"].rstrip("/")
    if "--gate" in sys.argv[1:]:
        return gate(base_url)
    problems = probe_until_healthy(lambda: probe(base_url))
    return run(problems, GitHubIssues(os.environ["NOTIFY"]), datetime.now(UTC))


if __name__ == "__main__":
    sys.exit(main())
