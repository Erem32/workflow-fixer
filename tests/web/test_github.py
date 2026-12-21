"""The address GitHub writes to, from the request to the job in a real PostgreSQL."""

import asyncio
import hashlib
import hmac
import json
import logging
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Any

import pytest
from distributed_cloud_scheduler.__main__ import create_event_loop
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from starlette.requests import Request

from workflow_fixer.bot import jobs
from workflow_fixer.web import app as web
from workflow_fixer.web.visitors import Limit

type Sql = Callable[[str], list[dict[str, object]]]

SECRET = "made-up-signing-secret"
COMMIT = "1234567890abcdef1234567890abcdef12345678"
SETTINGS = ["DATABASE_URL", "WORKFLOW_FIXER_WEBHOOK_SECRET", "ALLOWED_PROJECTS"]


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web, "visitors", Limit(1, 60, max_keys=10))


def _website() -> AbstractContextManager[TestClient]:
    """The website with its start and its end. The database needs this event loop on Windows."""
    return TestClient(web.app, backend_options={"loop_factory": create_event_loop})


def _switch_on(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    for name, value in zip(SETTINGS, [address, SECRET, "Octo/App"], strict=True):
        monkeypatch.setenv(name, value)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, database_url: str) -> Iterator[TestClient]:
    _switch_on(monkeypatch, database_url)
    with _website() as client:
        yield client


def _push(project: str = "octo/app", commit: str = COMMIT, **changes: Any) -> bytes:
    repository = {"full_name": project, "default_branch": "main"}
    message = {"ref": "refs/heads/main", "after": commit, "repository": repository}
    return json.dumps(message | changes).encode()


def _signed(body: bytes, event: str = "push") -> dict[str, str]:
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return {"X-Hub-Signature-256": f"sha256={signature}", "X-GitHub-Event": event}


def _send(client: TestClient, body: bytes, event: str = "push") -> tuple[int, str]:
    answer = client.post("/github", content=body, headers=_signed(body, event))
    return answer.status_code, answer.json()["result"]


def _jobs(sql: Sql) -> list[dict[str, object]]:
    return sql("SELECT type, payload, status, max_attempts, idempotency_key FROM jobs")


def test_a_push_becomes_one_job(github: TestClient, sql: Sql) -> None:
    assert _send(github, _push()) == (202, "saved")
    digest = hashlib.sha256(f"octo/app\n{COMMIT}".encode()).hexdigest()
    assert _jobs(sql) == [
        {
            "type": "scan_commit",
            "payload": {"project": "octo/app", "commit": COMMIT},
            "status": "PENDING",
            "max_attempts": 20,
            "idempotency_key": f"scan_commit:{digest}",
        }
    ]


def test_the_same_message_again_changes_nothing(github: TestClient, sql: Sql) -> None:
    assert _send(github, _push()) == (202, "saved")
    assert _send(github, _push()) == (200, "already there")
    assert _send(github, _push("OCTO/App")) == (200, "already there")
    assert len(_jobs(sql)) == 1


def test_the_same_message_many_times_at_once_gives_one_job(github: TestClient, sql: Sql) -> None:
    with ThreadPoolExecutor(10) as pool:
        answers = list(pool.map(lambda _: _send(github, _push()), range(10)))
    assert sorted(answers) == [(200, "already there")] * 9 + [(202, "saved")]
    assert len(_jobs(sql)) == 1


def test_another_commit_is_another_job(github: TestClient, sql: Sql) -> None:
    assert _send(github, _push(commit="a" * 40)) == (202, "saved")
    assert _send(github, _push(commit="b" * 40)) == (202, "saved")
    assert len(_jobs(sql)) == 2


def test_a_job_saved_by_an_older_version_counts_as_already_there(
    github: TestClient, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _send(github, _push()) == (202, "saved")
    monkeypatch.setattr(jobs, "MAX_ATTEMPTS", 7)
    assert _send(github, _push()) == (200, "already there")
    assert len(_jobs(sql)) == 1


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"X-Hub-Signature-256": ""},
        {"X-Hub-Signature-256": "sha256=" + "0" * 64},
        {"X-Hub-Signature-256": "nonsense"},
        {"X-Hub-Signature-256": "sha256=é".encode()},
        {"X-Hub-Signature-256": _signed(_push(commit="c" * 40))["X-Hub-Signature-256"]},
    ],
    ids=["missing", "empty", "wrong", "malformed", "not-ascii", "of-another-message"],
)
def test_without_the_right_signature_nothing_is_saved(
    github: TestClient, sql: Sql, headers: dict[str, str | bytes]
) -> None:
    raw = [(b"X-GitHub-Event", b"push")] + [
        (name.encode(), value if isinstance(value, bytes) else value.encode())
        for name, value in headers.items()
    ]
    answer = github.post("/github", content=_push(), headers=raw)
    assert answer.status_code == 403
    assert _jobs(sql) == []


def test_the_signature_is_checked_before_the_content_is_read(
    github: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object) -> None:
        raise AssertionError("the content was read")

    monkeypatch.setattr(web, "read_push", never)
    monkeypatch.setattr(json, "loads", never)
    answer = github.post("/github", content=b"not JSON", headers={"X-GitHub-Event": "push"})
    assert answer.status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        _push("octo/unknown"),
        _push(ref="refs/heads/other"),
        _push(ref="refs/tags/main"),
        _push(commit="0" * 40, deleted=True),
    ],
    ids=["unknown-project", "other-branch", "tag", "deleted-branch"],
)
def test_other_pushes_are_ignored(github: TestClient, sql: Sql, body: bytes) -> None:
    status, result = _send(github, body)
    assert status == 200
    assert result.startswith("ignored: ")
    assert _jobs(sql) == []


def test_githubs_first_message_is_answered(github: TestClient, sql: Sql) -> None:
    body = b'{"zen": "Design for failure.", "hook_id": 1}'
    assert _send(github, body, "ping") == (200, "ignored: only pushes count")
    assert _jobs(sql) == []


@pytest.mark.parametrize("body", [b"not JSON", b"[]", b"", _push(ref=5)])
def test_signed_nonsense_is_refused(github: TestClient, sql: Sql, body: bytes) -> None:
    assert _send(github, body)[0] == 400
    assert _jobs(sql) == []


def test_up_to_one_megabyte_is_read(github: TestClient) -> None:
    start, end = _push()[:-1] + b', "x": "', b'"}'
    body = start + b"x" * (1_000_000 - len(start) - len(end)) + end
    assert len(body) == 1_000_000
    assert _send(github, body) == (202, "saved")
    assert _send(github, body + b" ") == (413, "the message is too big")


def test_the_bytes_are_counted_while_they_arrive() -> None:
    """With a wrong Content-Length, and without waiting for the rest."""
    taken = 0

    async def receive() -> dict[str, object]:
        nonlocal taken
        taken += 1
        assert taken < 100, "nobody stops reading"
        return {"type": "http.request", "body": b"x" * 100_000, "more_body": True}

    headers = [(b"content-length", b"5")]
    request = Request({"type": "http", "method": "POST", "headers": headers}, receive)
    assert asyncio.run(web._message(request)) is None
    assert taken == 11


def test_a_message_that_stops_in_the_middle_is_no_crash(github: TestClient) -> None:
    async def receive() -> dict[str, object]:
        return {"type": "http.disconnect"}

    request = Request({"type": "http", "method": "POST", "headers": []}, receive)
    assert asyncio.run(web.hear_from_github(request)).status_code == 400


def test_the_deploy_can_ask_whether_the_bot_is_ready(
    github: TestClient, sql: Sql, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = github.get("/github")
    assert (answer.status_code, answer.json()) == (200, {"result": "ready"})

    sql("ALTER TABLE jobs RENAME TO jobs_away")
    try:
        # Remembered, so that nobody can keep the database busy by asking.
        assert github.get("/github").status_code == 200
        monkeypatch.setattr(jobs, "ASK_AGAIN_SECONDS", 0)
        answer = github.get("/github")
        assert (answer.status_code, answer.json()["result"]) == (503, "the database can't be used")
        assert github.get("/health").status_code == 200  # Azure must not restart it for that
    finally:
        sql("ALTER TABLE jobs_away RENAME TO jobs")
    assert github.get("/github").status_code == 200


def test_the_visitor_limits_do_not_block_github(github: TestClient) -> None:
    """The fixture allows one scan per minute, and all these come from the same address."""
    for number in range(20):
        assert _send(github, _push(commit=f"{number:040x}"))[0] in {200, 202}


@pytest.mark.parametrize("missing", SETTINGS[:2])
def test_without_a_setting_the_address_does_not_exist(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    _switch_on(monkeypatch, "postgresql+psycopg://u:p@127.0.0.1:1/jobs")
    monkeypatch.setenv(missing, "")
    with _website() as client:
        answer = client.post("/github", content=_push(), headers=_signed(_push()))
        assert answer.status_code == 404
        assert answer.json() == client.post("/never-existed").json()
        assert client.get("/github").status_code == 404
        assert client.get("/").status_code == 200
        assert client.get("/health").json()["status"] == "ok"


def test_the_bot_is_off_again_after_the_website_stops(
    monkeypatch: pytest.MonkeyPatch, database_url: str
) -> None:
    _switch_on(monkeypatch, database_url)
    with _website() as client:
        assert _send(client, _push())[0] == 202
    for name in SETTINGS:
        monkeypatch.delenv(name)
    with _website() as client:
        assert client.post("/github", content=_push()).status_code == 404


def test_an_unusable_database_address_switches_only_the_bot_off(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _switch_on(monkeypatch, "mysql://u:db-password@db/jobs")
    with _website() as client:
        assert client.post("/github", content=_push()).status_code == 404
        assert client.get("/health").status_code == 200
    assert "The bot is off: DATABASE_URL can't be used" in caplog.text
    assert "db-password" not in caplog.text


def test_an_unreachable_database_is_an_error_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    # Nothing listens on port 1.
    _switch_on(monkeypatch, "postgresql+psycopg://db-user:db-password@127.0.0.1:1/jobs")
    body = _push(note="private text")
    with _website() as client:
        answer = client.post("/github", content=body, headers=_signed(body))
        assert answer.status_code == 503
        assert client.get("/health").status_code == 200
    printed = capfd.readouterr()
    everything = caplog.text + answer.text + printed.out + printed.err
    assert "The job wasn't saved: OperationalError" in caplog.text
    for private in (SECRET, "db-password", "db-user", "private text", COMMIT):
        assert private not in everything


def test_a_database_without_tables_is_an_error(
    github: TestClient, sql: Sql, caplog: pytest.LogCaptureFixture
) -> None:
    sql("ALTER TABLE jobs RENAME TO jobs_away")
    try:
        assert _send(github, _push())[0] == 503
    finally:
        sql("ALTER TABLE jobs_away RENAME TO jobs")
    assert "UndefinedTable" in caplog.text
    assert COMMIT not in caplog.text
    # Sending it again later works.
    assert _send(github, _push()) == (202, "saved")


def test_a_slow_database_does_not_keep_github_waiting(
    github: TestClient, database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert jobs.TIME_LIMIT_SECONDS < 10
    monkeypatch.setattr(jobs, "TIME_LIMIT_SECONDS", 0.5)
    engine = create_engine(database_url)
    with engine.connect() as blocker:
        # If our own limit is missing, PostgreSQL ends the lock, and this fails instead of hanging.
        blocker.execute(text("SET idle_in_transaction_session_timeout = '3s'"))
        blocker.execute(text("LOCK TABLE jobs IN ACCESS EXCLUSIVE MODE"))
        assert _send(github, _push())[0] == 503
    engine.dispose()
    assert _send(github, _push()) == (202, "saved")


def test_a_good_message_leaves_no_private_text_in_the_log(
    github: TestClient, database_url: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert _send(github, _push(note="private text"))[0] == 202
    for private in (SECRET, database_url, "private text"):
        assert private not in caplog.text


def test_the_website_without_the_bot_loads_nothing_of_the_database() -> None:
    code = (
        "import sys, workflow_fixer.web.app;"
        "print({'sqlalchemy', 'distributed_cloud_scheduler'} & set(sys.modules))"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.stdout.strip() == "set()"
