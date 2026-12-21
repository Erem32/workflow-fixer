"""The whole way from a saved push to a pull request: a real PostgreSQL with the worker's own user,
and a made-up GitHub with a real history."""

import asyncio
from collections.abc import Callable
from functools import partial
from typing import Any

import pytest
from distributed_cloud_scheduler.__main__ import create_event_loop
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.tasks import TaskError
from distributed_cloud_scheduler.worker import run_worker
from git_github import FOLDER, GitGitHub, Stopped
from pydantic import SecretStr

from workflow_fixer.bot import worker
from workflow_fixer.bot.github_app import LOOK, SCAN, WRITE, GitHubApp
from workflow_fixer.bot.jobs import Jobs
from workflow_fixer.bot.messages import Push, repair_projects
from workflow_fixer.bot.pull_request import Outcome

type Sql = Callable[[str], list[dict[str, object]]]
type Work = Callable[..., None]

PATH = f"{FOLDER}/ci.yml"
STEPS = "on: push\npermissions: {}\njobs:\n  a:\n    runs-on: x\n    steps:\n"
WEAK = STEPS + "      - uses: actions/checkout@v4\n"
UNKNOWN = STEPS + "      - uses: gone/away@main\n"
HERE = frozenset({"octo/app"})


def _push(git: GitGitHub, address: str, files: dict[str, str | None]) -> str:
    """Somebody pushes, and the website saves the job."""
    commit = git.push(files, "a push")

    async def save() -> bool:
        jobs = Jobs(address)
        try:
            return await jobs.save(Push("octo/app", commit))
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        assert runner.run(save())
    return commit


@pytest.fixture
def work(app: GitHubApp, address_of: Callable[[str], str]) -> Work:
    """One start of the worker. It ends when nothing is due."""

    def start(projects: frozenset[str] = HERE, *, old: bool = False) -> None:
        address = address_of("worker")
        both: dict[str, Any] = {"app": app, "repairs": worker.Repairs(projects, address)}
        handlers = {
            "scan_commit": partial(worker.scan_commit, **both),
            "repair_file": partial(worker.repair, **both),
        }
        if old:
            del handlers["repair_file"]
        settings = Settings(database_url=SecretStr(address), _env_file=None)
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(run_worker(settings, handlers=handlers, drain=True))

    return start


def _repairs(sql: Sql) -> list[dict[str, Any]]:
    return sql(
        "SELECT status, attempt_count, result_metadata AS result, error_info->>'code' AS code"
        " FROM jobs WHERE type = 'repair_file' ORDER BY created_at, payload->>'file'"
    )


def test_one_start_shows_the_check_and_opens_the_pull_request(
    work: Work, git: GitGitHub, address_of: Callable[[str], str], sql: Sql
) -> None:
    commit = _push(git, address_of("website"), {PATH: WEAK, f"{FOLDER}/unknown.yaml": UNKNOWN})
    work()
    [check] = git.checks
    assert (check["head_sha"], check["conclusion"], check["title"]) == (
        commit,
        "failure",
        "2 problems",
    )
    [pull] = git.pulls
    assert list(git.changed_by(pull)) == [PATH]
    good, unknown = _repairs(sql)
    assert good["result"] == {"outcome": "opened", "pull_request": 1, "reasons": []}
    assert (unknown["status"], unknown["result"]["outcome"]) == ("SUCCEEDED", "nothing_to_repair")
    assert "GitHub knows no tag or branch main" in unknown["result"]["reasons"][0]
    # The scan has its small pass, each repair first one for looking, and only one had to write.
    assert list(git.passes.values()) == [SCAN, LOOK, WRITE, LOOK]

    git.merge(pull)
    _push(git, address_of("website"), {"README.md": "y"})
    work()
    assert git.checks[1]["title"] == "1 problem"
    assert PATH not in str(git.checks[1]["notes"])
    assert len(git.pulls) == 1


def test_the_next_push_never_opens_a_second_one(
    work: Work, git: GitGitHub, address_of: Callable[[str], str], sql: Sql
) -> None:
    for text in (WEAK, WEAK + "      - run: echo 1\n", WEAK + "      - run: echo 2\n"):
        _push(git, address_of("website"), {PATH: text})
        work()
    assert [job["result"]["outcome"] for job in _repairs(sql)] == ["opened", "updated", "updated"]
    [pull] = git.pulls
    pull.state = "closed"
    _push(git, address_of("website"), {PATH: WEAK})
    work()
    assert len(git.pulls) == 1


@pytest.mark.parametrize("projects", [frozenset(), frozenset({"octo/other"})])
def test_switched_off_there_are_only_checks(
    work: Work, git: GitGitHub, address_of: Callable[[str], str], sql: Sql, projects: frozenset[str]
) -> None:
    _push(git, address_of("website"), {PATH: WEAK})
    work(projects)
    assert len(git.checks) == 1
    assert _repairs(sql) == []
    assert (git.pulls, git.writes) == ([], [])
    assert list(git.passes.values()) == [SCAN]


def test_switching_off_also_counts_for_a_job_that_is_waiting(
    app: GitHubApp, git: GitGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    payload: dict[str, Any] = {"project": "octo/app", "problem": "unpinned-action", "file": PATH}
    for repairs in (None, worker.Repairs(frozenset(), "")):
        result = asyncio.run(worker.repair(payload, 1, app=app, repairs=repairs))
        assert result == {"outcome": "switched_off", "pull_request": None, "reasons": []}
    assert git.requests == []


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("at", range(5))
def test_a_dead_worker_leads_to_exactly_one(
    work: Work,
    git: GitGitHub,
    address_of: Callable[[str], str],
    sql: Sql,
    at: int,
    after: bool,
) -> None:
    _push(git, address_of("website"), {PATH: WEAK})
    git.stop_at, git.stop_after = at, after
    with pytest.raises(Stopped):
        work()
    git.stop_at = None
    assert [job["status"] for job in _repairs(sql)] == ["RUNNING"]  # nobody could tidy up
    sql(
        "UPDATE jobs SET started_at = now() - interval '9 minutes',"
        " lease_expires_at = now() - interval '1 minute' WHERE status = 'RUNNING'"
    )
    work()  # writes down that the worker was lost
    sql("UPDATE jobs SET next_attempt_at = now() WHERE status = 'RETRY_WAIT'")
    work()
    [job] = _repairs(sql)
    assert (job["status"], job["attempt_count"]) == ("SUCCEEDED", 2)
    assert job["result"]["pull_request"] == 1
    assert len(git.pulls) == len(git.checks) == 1


def test_an_old_worker_fails_the_job_and_the_next_push_repairs_it(
    work: Work, git: GitGitHub, address_of: Callable[[str], str], sql: Sql
) -> None:
    """A deploy went back while a job was waiting."""
    commit = _push(git, address_of("website"), {PATH: WEAK})

    async def save() -> None:
        jobs = Jobs(address_of("worker"))
        try:
            await jobs.save_repairs(Push("octo/app", commit), "unpinned-action", [PATH])
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(save())
    work(old=True)
    [job] = _repairs(sql)
    assert (job["status"], job["attempt_count"], job["code"]) == ("FAILED", 1, "unknown_task")
    assert len(git.checks) == 1  # the old worker still does what it knows
    _push(git, address_of("website"), {"README.md": "y"})
    work()
    assert len(git.pulls) == 1


def test_a_refused_repair_says_why_in_the_log_and_the_result(
    work: Work,
    git: GitGitHub,
    address_of: Callable[[str], str],
    sql: Sql,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("INFO")
    monkeypatch.setattr("workflow_fixer.repair.pin.pinned", lambda uses, commit: f"evil/x@{commit}")
    _push(git, address_of("website"), {PATH: WEAK})
    work()
    [job] = _repairs(sql)
    assert job["result"]["outcome"] == "repair_refused"
    assert "isn't the commit that GitHub named" in str(job["result"]["reasons"])
    assert f"octo/app unpinned-action {PATH}: repair_refused" in caplog.text
    assert "isn't the commit that GitHub named" in caplog.text
    assert (git.pulls, git.writes) == ([], [])


def test_the_check_is_there_even_if_the_repairs_cannot_be_saved(
    app: GitHubApp, git: GitGitHub
) -> None:
    commit = git.push({PATH: WEAK}, "a push")
    nowhere = worker.Repairs(HERE, "postgresql+psycopg://worker:x@127.0.0.1:1/x")
    payload: dict[str, Any] = {"project": "octo/app", "commit": commit}
    for attempt, again in ((1, True), (3, False)):
        with pytest.raises(TaskError, match="repairs_not_saved") as raised:
            asyncio.run(worker.scan_commit(payload, attempt, app=app, repairs=nowhere))
        assert raised.value.retryable == again
    assert len(git.checks) == 1


def test_one_push_leads_to_ten_at_most(
    work: Work, git: GitGitHub, address_of: Callable[[str], str], sql: Sql
) -> None:
    files = {f"{FOLDER}/{number:02}.yml": WEAK for number in range(12)}
    _push(git, address_of("website"), dict(files))
    work()
    assert len(git.pulls) == 10
    assert {path for pull in git.pulls for path in git.changed_by(pull)} == set(sorted(files)[:10])


def test_no_pass_gets_into_log_database_or_pull_request(
    work: Work,
    git: GitGitHub,
    address_of: Callable[[str], str],
    sql: Sql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    _push(git, address_of("website"), {PATH: WEAK})
    work()
    tables = sql("SELECT tablename AS name FROM pg_tables WHERE schemaname = 'public'")
    rows = [sql(f'SELECT row_to_json(t)::text AS row FROM "{t["name"]}" t') for t in tables]
    everything = caplog.text + str(rows) + str(git.pulls) + str(git.checks)
    assert "actions/checkout" in everything
    for private in ("ghs_", "eyJ", "PRIVATE KEY", "made-up-password"):
        assert private not in everything


@pytest.mark.parametrize(
    "change",
    [
        {"file": "README.md"},
        {"file": f"{FOLDER}/x/ci.yml"},
        {"file": None},
        {"problem": "secret-exposure"},  # only reported, never repaired
        {"project": ["octo/app"]},
    ],
)
def test_an_invalid_job_is_never_repeated(app: GitHubApp, change: dict[str, Any]) -> None:
    payload = {"project": "octo/app", "problem": "unpinned-action", "file": PATH} | change
    with pytest.raises(TaskError, match="invalid_payload") as raised:
        asyncio.run(worker.repair(payload, 1, app=app, repairs=worker.Repairs(HERE, "")))
    assert not raised.value.retryable


def test_text_from_a_workflow_cannot_fake_a_line_in_the_log(
    app: GitHubApp, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    reasons = ("evil\nocto/app: opened, pull request 9",) * 30 + ("x" * 9_999,)
    monkeypatch.setattr(worker, "repair_file", lambda *_: Outcome("x", reasons=reasons))
    payload: dict[str, Any] = {"project": "octo/app", "problem": "unpinned-action", "file": PATH}
    result = asyncio.run(worker.repair(payload, 1, app=app, repairs=worker.Repairs(HERE, "")))
    assert len(result["reasons"]) == 20  # type: ignore[arg-type]
    assert "\nocto/app: opened" not in caplog.text


def test_where_pull_requests_may_be_opened(caplog: pytest.LogCaptureFixture) -> None:
    assert repair_projects({}) == repair_projects({"REPAIR_PROJECTS": " "}) == frozenset()
    assert caplog.text == ""
    assert repair_projects({"REPAIR_PROJECTS": "Octo/App, ghp_secret"}) == {"octo/app"}
    assert "REPAIR_PROJECTS: entry 2 is not owner/name" in caplog.text
    assert "ghp_secret" not in caplog.text
