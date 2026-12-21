"""The worker, from a saved job to its result in a real PostgreSQL. GitHub is always made up."""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from distributed_cloud_scheduler.__main__ import create_event_loop
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.jobs import MAX_PAYLOAD_BYTES
from distributed_cloud_scheduler.retries import RetryPolicy
from distributed_cloud_scheduler.tasks import TaskError, execute_task
from distributed_cloud_scheduler.worker import run_worker
from private_github import PrivateGitHub
from pydantic import SecretStr

from workflow_fixer.bot import jobs, worker
from workflow_fixer.bot.github_app import GitHubApp
from workflow_fixer.bot.messages import Push
from workflow_fixer.entry_points.cli import main as wg
from workflow_fixer.github_files import (
    GitHubUnreachable,
    InvalidProject,
    NoWorkflows,
    ProjectNotFound,
    RequestLimitReached,
    TooBig,
    download_workflows,
)

type Sql = Callable[[str], list[dict[str, object]]]

COMMIT = "1234567890abcdef1234567890abcdef12345678"
PAYLOAD: dict[str, Any] = {"project": "octo/app", "commit": COMMIT}
BAD = "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n      - uses: octo/action@v1\n"
PRIVATE = "private-text-from-github"
NO_APP = "No GitHub App: results are saved, but not shown on GitHub.\n"


def _github(monkeypatch: pytest.MonkeyPatch, answer: dict[str, str] | Exception) -> None:
    def download(project: str, commit: str, *, access: str | None) -> dict[str, str]:
        assert (project, commit, access) == ("octo/app", COMMIT, None)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(worker, "download_workflows", download)


def _run(payload: dict[str, Any] = PAYLOAD, attempt: int = 1) -> dict[str, Any]:
    """As the scheduler does it, also with its check of the result."""
    handlers = {"scan_commit": worker.scan_commit}
    return asyncio.run(execute_task("scan_commit", payload, attempt, handlers=handlers))


def test_the_result_is_the_report_of_wg_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        ".github/workflows/bad.yml": BAD,
        ".github/workflows/broken.yml": "on: [",
        ".github/workflows/good.yml": "on: push\npermissions: {}\njobs: {a: {runs-on: x}}",
    }
    (tmp_path / ".github/workflows").mkdir(parents=True)
    for path, text in files.items():
        (tmp_path / path).write_text(text, encoding="utf-8")
    _github(monkeypatch, files)
    result = _run()

    monkeypatch.chdir(tmp_path)
    wg(["scan", ".", "--format", "json"])
    expected = json.loads(capsys.readouterr().out)
    assert result["workflows"] == expected["workflows"]
    assert len(result["workflows"]) == 2
    assert len(result["errors"]) == len(expected["errors"]) == 1
    assert "broken.yml" in result["errors"][0]


def test_exactly_this_commit_is_downloaded(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        asked.append(str(request.url))
        if request.url.host == "raw.githubusercontent.com":
            return httpx2.Response(200, text=BAD)
        raw = f"https://raw.githubusercontent.com/octo/app/{COMMIT}/.github/workflows/ci.yml"
        entry = {"name": "ci.yml", "path": ".github/workflows/ci.yml", "size": 9}
        return httpx2.Response(200, json=[entry | {"download_url": raw}])

    fake = partial(download_workflows, transport=httpx2.MockTransport(answer))
    monkeypatch.setattr(worker, "download_workflows", fake)
    assert [workflow["path"] for workflow in _run()["workflows"]] == [".github/workflows/ci.yml"]
    assert len(asked) == 2
    assert all(COMMIT in address for address in asked)


@pytest.mark.parametrize("reason", [NoWorkflows("no files"), TooBig("101 files")])
def test_nothing_to_check_is_a_result_that_says_why(
    monkeypatch: pytest.MonkeyPatch, reason: Exception
) -> None:
    _github(monkeypatch, reason)
    assert _run() == {"format_version": 1, "workflows": [], "errors": [str(reason)]}


def test_a_big_report_is_shortened_and_still_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    step = "      - uses: octo/zażółć-{}@v1\n"
    text = BAD + "".join(step.format(number) for number in range(2_000))
    _github(monkeypatch, {"ci.yml": text})
    result = _run()
    size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
    assert MAX_PAYLOAD_BYTES - 1_000 < size <= MAX_PAYLOAD_BYTES
    assert result["shortened"]["findings_left_out"] > 1_000


def test_a_name_postgresql_cannot_store_is_no_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _github(monkeypatch, {"ci.yml": 'name: "a\\0b"\n' + BAD})
    assert _run()["workflows"][0]["name"] == "a\ufffdb"


@pytest.mark.parametrize(
    ("error", "code", "retryable"),
    [
        (GitHubUnreachable(PRIVATE), "github_unreachable", True),
        (RequestLimitReached(PRIVATE), "github_limit_reached", True),
        (InvalidProject(PRIVATE), "invalid_payload", False),
    ],
)
def test_what_happens_after_an_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception, code: str, retryable: bool
) -> None:
    _github(monkeypatch, error)
    for attempt in (1, 19):
        with pytest.raises(TaskError) as raised:
            _run(attempt=attempt)
        assert (raised.value.code, raised.value.retryable) == (code, retryable)
        assert PRIVATE not in str(raised.value)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (RuntimeError(PRIVATE), "unexpected_error"),
        # GitHub may need a moment after a push, but a commit that is gone stays gone.
        (ProjectNotFound(PRIVATE), "commit_not_found"),
    ],
)
def test_without_much_hope_it_is_tried_three_times_and_not_shown(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception, code: str
) -> None:
    _github(monkeypatch, error)
    retries = []
    for attempt in (1, 2, 3):
        with pytest.raises(TaskError, match=code) as raised:
            _run(attempt=attempt)
        retries.append(raised.value.retryable)
    assert retries == [True, True, False]
    assert ("RuntimeError" in caplog.text) == isinstance(error, RuntimeError)
    assert PRIVATE not in caplog.text


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"project": "octo/app"},
        {"project": "octo/app", "commit": None},
        {"project": "octo/app", "commit": "main"},
        {"project": "octo/app", "commit": COMMIT + "\n"},
        {"project": ["octo/app"], "commit": COMMIT},
        {"project": "octo/app/../x", "commit": COMMIT},
    ],
)
def test_an_invalid_job_is_never_repeated(payload: dict[str, Any]) -> None:
    with pytest.raises(TaskError, match="invalid_payload") as raised:
        _run(payload)
    assert not raised.value.retryable


def test_a_slow_scan_does_not_stop_the_rest_of_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    go_on = threading.Event()
    _github(monkeypatch, {"ci.yml": BAD})
    monkeypatch.setattr(worker, "scan_files", lambda files: go_on.wait(5) and ([], []))

    async def check() -> None:
        job = asyncio.create_task(worker.scan_commit(PAYLOAD, 1))
        await asyncio.sleep(0.05)
        # If the scan blocked everything, this line would only come after 5 seconds.
        assert not go_on.is_set() and not job.done()
        go_on.set()
        assert (await job)["workflows"] == []

    started = time.monotonic()
    asyncio.run(check())
    assert time.monotonic() - started < 3


def test_a_scan_that_takes_too_long_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker, "SCAN_SECONDS", 0.05)
    _github(monkeypatch, {"ci.yml": BAD})
    monkeypatch.setattr(worker, "scan_files", lambda files: time.sleep(0.3))
    with pytest.raises(TaskError, match="too_slow") as raised:
        _run(attempt=3)
    assert not raised.value.retryable


def test_our_limits_fit_to_those_of_the_scheduler() -> None:
    settings = Settings(
        database_url=SecretStr("postgresql+psycopg://db/jobs"),
        _env_file=None,
        **{name.lower(): value for name, value in worker.DEFAULTS.items()},  # type: ignore[arg-type]
    )
    assert settings.worker_task_timeout_seconds < settings.worker_lease_seconds
    assert settings.worker_task_timeout_seconds > worker.SCAN_SECONDS


def test_the_attempts_outlast_githubs_hourly_limit() -> None:
    policy = RetryPolicy(
        float(worker.DEFAULTS["EXECUTION_RETRY_BASE_SECONDS"]),
        float(worker.DEFAULTS["EXECUTION_RETRY_MAX_SECONDS"]),
    )
    # 0.5: the pauses are partly random, and this is the middle.
    pauses = [policy.delay_seconds(attempt, sample=0.5) for attempt in range(1, jobs.MAX_ATTEMPTS)]
    assert pauses[:3] == [90, 180, 225]
    assert sum(pauses) > 65 * 60


# With the GitHub App

PATH = ".github/workflows/ci.yml"


def _run_with(app: GitHubApp, attempt: int = 1) -> dict[str, Any]:
    handlers = {"scan_commit": partial(worker.scan_commit, app=app)}
    return asyncio.run(execute_task("scan_commit", PAYLOAD, attempt, handlers=handlers))


def test_a_private_project_is_scanned_and_the_result_shown(
    app: GitHubApp, github: PrivateGitHub
) -> None:
    github.files = {PATH: BAD}
    result = _run_with(app)
    assert [workflow["path"] for workflow in result["workflows"]] == [PATH]
    [check] = github.checks
    assert (check["conclusion"], check["title"]) == ("failure", "2 problems")
    assert [(note["path"], note["start_line"]) for note in check["notes"]] == [(PATH, 6), (PATH, 3)]
    _run_with(app)  # as after a worker that died before saving
    assert len(github.checks) == 1


def test_no_workflows_is_shown_in_grey(app: GitHubApp, github: PrivateGitHub) -> None:
    github.files = {".github/workflows/README.md": "x"}
    result = _run_with(app)
    assert "no workflow files" in result["errors"][0]
    [check] = github.checks
    assert (check["conclusion"], check["title"]) == ("neutral", "Nothing was checked")


def test_no_rights_is_tried_three_times_and_the_log_says_why(
    app: GitHubApp, github: PrivateGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    github.installed = False
    retries = []
    for attempt in (1, 2, 3):
        with pytest.raises(TaskError, match="github_app_refused") as raised:
            _run_with(app, attempt)
        retries.append(raised.value.retryable)
    assert retries == [True, True, False]
    assert "isn't installed" in caplog.text


def test_a_result_that_github_does_not_take_is_not_saved(
    app: GitHubApp, github: PrivateGitHub
) -> None:
    github.files = {PATH: BAD}
    github.interrupt = lambda method, path: (
        httpx2.Response(500) if path.endswith("/check-runs") and method == "POST" else None
    )
    with pytest.raises(TaskError, match="github_unreachable") as raised:
        _run_with(app, 19)
    assert raised.value.retryable


# From here on with the database.


def _save(address: str) -> bool:
    async def save() -> bool:
        saved = jobs.Jobs(address)
        try:
            return await saved.save(Push("octo/app", COMMIT))
        finally:
            await saved.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        return runner.run(save())


def _work(address: str, **settings: Any) -> None:
    """One worker that stops when nothing is due."""
    configured = Settings(database_url=SecretStr(address), _env_file=None, **settings)
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(run_worker(configured, handlers={"scan_commit": worker.scan_commit}, drain=True))


def _job(sql: Sql) -> dict[str, Any]:
    [job] = sql("SELECT status, attempt_count, result_metadata, error_info FROM jobs")
    return job


def test_a_saved_job_gets_its_result(
    monkeypatch: pytest.MonkeyPatch, database_url: str, sql: Sql
) -> None:
    _github(monkeypatch, {".github/workflows/ci.yml": BAD})
    assert _save(database_url)
    _work(database_url)
    job = _job(sql)
    assert (job["status"], job["attempt_count"], job["error_info"]) == ("SUCCEEDED", 1, None)
    assert job["result_metadata"] == _run()

    # The same message again: no new job, and the finished one isn't done again.
    _github(monkeypatch, AssertionError("downloaded again"))
    assert not _save(database_url)
    _work(database_url)
    assert _job(sql) == job


def test_neither_key_nor_pass_get_into_the_database(
    app: GitHubApp,
    github: PrivateGitHub,
    database_url: str,
    sql: Sql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG")
    github.files = {PATH: BAD}
    _save(database_url)
    configured = Settings(database_url=SecretStr(database_url), _env_file=None)
    handlers = {"scan_commit": partial(worker.scan_commit, app=app)}
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(run_worker(configured, handlers=handlers, drain=True))
    assert _job(sql)["status"] == "SUCCEEDED"
    assert len(github.checks) == 1
    tables = sql("SELECT tablename AS name FROM pg_tables WHERE schemaname = 'public'")
    assert len(tables) > 2
    everything = caplog.text + "".join(
        str(sql(f'SELECT row_to_json(t)::text AS row FROM "{table["name"]}" t')) for table in tables
    )
    assert "octo/app" in everything
    for private in ("ghs_", "eyJ", "PRIVATE KEY", "token=secret"):
        assert private not in everything


def test_githubs_limit_means_later_and_a_missing_commit_ends_the_job(
    monkeypatch: pytest.MonkeyPatch, database_url: str, sql: Sql
) -> None:
    _save(database_url)
    _github(monkeypatch, RequestLimitReached(PRIVATE))
    _work(database_url)
    job = _job(sql)
    assert job["status"] == "RETRY_WAIT"
    assert job["error_info"] == {"code": "github_limit_reached", "retryable": True}

    _github(monkeypatch, ProjectNotFound(PRIVATE))
    for attempt, status in ((2, "RETRY_WAIT"), (3, "FAILED")):
        sql("UPDATE jobs SET next_attempt_at = now() - interval '1 second'")
        _work(database_url)
        job = _job(sql)
        assert (job["status"], job["attempt_count"]) == (status, attempt)
    assert job["error_info"] == {"code": "commit_not_found", "retryable": False}
    everything = sql("SELECT row_to_json(a)::text AS row FROM job_attempts a")
    assert len(everything) == 3
    assert PRIVATE not in str(everything)


def test_a_worker_that_lost_its_job_cannot_save_a_second_result(
    monkeypatch: pytest.MonkeyPatch, database_url: str, sql: Sql
) -> None:
    """The first worker is so slow that its time is up, and a second one does the job."""
    _save(database_url)
    started, finish = threading.Event(), threading.Event()

    def slow(project: str, commit: str, *, access: str | None) -> dict[str, str]:
        started.set()
        assert finish.wait(20)
        return {"slow.yml": BAD}

    monkeypatch.setattr(worker, "download_workflows", slow)
    first = threading.Thread(target=_work, args=[database_url])
    first.start()
    try:
        assert started.wait(10)
        sql(
            "UPDATE jobs SET started_at = now() - interval '1 hour', "
            "lease_expires_at = now() - interval '1 second'"
        )
        _github(monkeypatch, {"second.yml": BAD})
        _work(database_url)  # writes down that the first attempt was lost
        sql("UPDATE jobs SET next_attempt_at = now() - interval '1 second'")
        _work(database_url)
    finally:
        finish.set()
        first.join(20)
    job = _job(sql)
    assert (job["status"], job["attempt_count"]) == ("SUCCEEDED", 2)
    assert [workflow["path"] for workflow in job["result_metadata"]["workflows"]] == ["second.yml"]
    attempts = sql("SELECT status FROM job_attempts ORDER BY attempt_number")
    assert [attempt["status"] for attempt in attempts] == ["FAILED", "SUCCEEDED"]


def _command(*arguments: str, **variables: str) -> subprocess.CompletedProcess[str]:
    ours = {name: value for name, value in os.environ.items() if "WORKFLOW_FIXER" not in name}
    return subprocess.run(
        [sys.executable, "-m", "workflow_fixer.bot.worker", *arguments],
        env=ours | variables,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_command_stops_when_nothing_is_left(database_url: str) -> None:
    result = _command("--drain", DATABASE_URL=database_url)
    assert (result.returncode, result.stdout, result.stderr) == (0, "", NO_APP)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("mysql://db-user:db-password@db-host/jobs", "must use the postgresql+psycopg driver"),
        ("postgresql+psycopg://db-user:db-password@127.0.0.1:1/jobs", "OperationalError"),
    ],
)
def test_a_wrong_database_stops_the_command_without_showing_secrets(
    address: str, expected: str
) -> None:
    result = _command("--drain", DATABASE_URL=address)
    assert result.returncode == 1
    assert expected in result.stderr
    for private in ("db-user", "db-password", "db-host", "127.0.0.1", "Traceback"):
        assert private not in result.stderr + result.stdout


def test_the_started_worker_gives_the_app_to_its_jobs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app: GitHubApp, github: PrivateGitHub
) -> None:
    file = tmp_path / "bot.pem"
    file.write_bytes(
        app.key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption())
    )
    for name in worker.DEFAULTS:
        monkeypatch.setenv(name, worker.DEFAULTS[name])  # so main() leaves nothing behind
    monkeypatch.setenv("WORKFLOW_FIXER_APP_ID", app.app_id)
    monkeypatch.setenv("WORKFLOW_FIXER_APP_KEY_FILE", str(file))
    given: dict[str, Any] = {}
    monkeypatch.setattr("distributed_cloud_scheduler.worker.main", given.update)

    worker.main()

    github.files = {PATH: BAD}
    asyncio.run(execute_task("scan_commit", PAYLOAD, 1, handlers=given))
    assert len(github.checks) == 1


def test_a_wrong_key_file_stops_the_command_without_showing_it(tmp_path: Path) -> None:
    file = tmp_path / "private-name"
    file.write_text("private-content", encoding="utf-8")
    result = _command(
        "--drain",
        DATABASE_URL="postgresql+psycopg://127.0.0.1:1/jobs",
        WORKFLOW_FIXER_APP_ID="12345",
        WORKFLOW_FIXER_APP_KEY_FILE=str(file),
    )
    assert result.returncode == 1
    assert "WORKFLOW_FIXER_APP_KEY_FILE isn't a private key" in result.stderr
    for private in ("private-name", "private-content", "Traceback"):
        assert private not in result.stderr + result.stdout


def test_the_command_uses_our_limits_unless_a_variable_changes_them() -> None:
    """100 seconds are too short for our 240, but would be fine for the scheduler's own 15."""
    address = "postgresql+psycopg://127.0.0.1:1/jobs"
    result = _command("--drain", DATABASE_URL=address, WORKER_LEASE_SECONDS="100")
    assert result.returncode == 1
    assert "WORKER_LEASE_SECONDS must exceed" in result.stderr


def test_after_the_signal_to_stop_the_job_is_finished_first(database_url: str, sql: Sql) -> None:
    """Docker and Azure stop a program with SIGTERM. Here it arrives in the middle of a job."""
    _save(database_url)
    program = f"""
import signal
from workflow_fixer.bot import worker

def download(project, commit, *, access):
    signal.raise_signal(signal.SIGTERM)
    return {{"ci.yml": {BAD!r}}}

worker.download_workflows = download
worker.main()
"""
    result = subprocess.run(
        [sys.executable, "-c", program],
        env=os.environ | {"DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert (result.returncode, result.stderr) == (0, NO_APP)
    assert _job(sql)["status"] == "SUCCEEDED"
