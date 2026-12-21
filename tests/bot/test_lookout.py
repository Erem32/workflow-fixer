"""The lookout: from GitHub's newest commit to the job in a real PostgreSQL."""

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx2
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from distributed_cloud_scheduler.__main__ import create_event_loop
from private_github import PrivateGitHub

from workflow_fixer.bot import lookout
from workflow_fixer.bot.github_app import GitHubApp
from workflow_fixer.bot.jobs import Jobs
from workflow_fixer.bot.messages import Push

type Sql = Callable[[str], list[dict[str, object]]]


@pytest.fixture
def start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, app: GitHubApp, github: PrivateGitHub
) -> Callable[[str], None]:
    file = tmp_path / "bot.pem"
    file.write_bytes(
        app.key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption())
    )
    monkeypatch.setenv("WORKFLOW_FIXER_APP_ID", app.app_id)
    monkeypatch.setenv("WORKFLOW_FIXER_APP_KEY_FILE", str(file))
    monkeypatch.setenv("ALLOWED_PROJECTS", "Octo/App")

    def run(address: str) -> None:
        monkeypatch.setenv("DATABASE_URL", address)
        lookout.main()

    return run


def _jobs(sql: Sql) -> list[dict[str, object]]:
    return sql("SELECT payload, max_attempts, idempotency_key FROM jobs ORDER BY created_at")


def test_a_missed_push_is_saved_once(
    start: Callable[[str], None], github: PrivateGitHub, database_url: str, sql: Sql
) -> None:
    github.newest = "a" * 40
    start(database_url)
    start(database_url)
    [job] = _jobs(sql)
    assert job["payload"] == {"project": "octo/app", "commit": "a" * 40}

    github.newest = "b" * 40
    start(database_url)
    assert len(_jobs(sql)) == 2


def test_it_is_the_same_job_as_the_websites(
    start: Callable[[str], None], github: PrivateGitHub, database_url: str, sql: Sql
) -> None:
    """Whoever comes second finds the job already there."""

    async def website() -> bool:
        jobs = Jobs(database_url)
        try:
            return await jobs.save(Push("octo/app", github.newest))
        finally:
            await jobs.close()

    start(database_url)
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        assert not runner.run(website())
    assert len(_jobs(sql)) == 1


def test_one_silent_project_does_not_hide_the_others(
    start: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    database_url: str,
    sql: Sql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("ALLOWED_PROJECTS", "another/project,octo/app")
    with pytest.raises(SystemExit) as stopped:
        start(database_url)
    assert stopped.value.code == 1  # so that somebody sees it
    assert len(_jobs(sql)) == 1
    assert "another/project: " in caplog.text


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, json=[]),
        httpx2.Response(200, json=[{"sha": "main"}]),
        httpx2.Response(200, text="no JSON"),
        httpx2.Response(409, json={"message": "Git Repository is empty."}),
        httpx2.Response(404),
    ],
)
def test_a_strange_answer_saves_nothing(
    start: Callable[[str], None],
    github: PrivateGitHub,
    database_url: str,
    sql: Sql,
    answer: httpx2.Response,
) -> None:
    github.interrupt = lambda method, path: answer if path.endswith("/commits") else None
    with pytest.raises(SystemExit):
        start(database_url)
    assert _jobs(sql) == []


def test_a_wrong_setting_stops_it_without_showing_secrets(
    start: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    for address in ("", "mysql://u:private@h/d", "postgresql+psycopg://u:private@127.0.0.1:1/d"):
        with pytest.raises(SystemExit):
            start(address)
    monkeypatch.setenv("WORKFLOW_FIXER_APP_KEY_FILE", str(tmp_path / "private"))
    with pytest.raises(SystemExit):
        start("postgresql+psycopg://127.0.0.1:1/d")
    assert "can't be read" in caplog.text
    assert "private" not in caplog.text


def test_without_a_project_it_says_so(
    start: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    monkeypatch.setenv("ALLOWED_PROJECTS", "")
    with pytest.raises(SystemExit):
        start(database_url)
