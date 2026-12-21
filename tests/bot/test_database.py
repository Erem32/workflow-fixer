"""The database's users, with a real PostgreSQL: each one can do its work, and nothing more."""

import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from database_users import USERS
from distributed_cloud_scheduler.__main__ import create_event_loop
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.worker import run_worker
from psycopg.errors import InsufficientPrivilege
from pydantic import JsonValue, SecretStr

from workflow_fixer.bot.database import ADDRESS_VARIABLES, InvalidSetup, passwords, set_up
from workflow_fixer.bot.jobs import Jobs
from workflow_fixer.bot.messages import Push

type Sql = Callable[[str], list[dict[str, object]]]

QUESTION = (Path(__file__).parents[2] / "infra/bot/due_jobs.sql").read_text(encoding="utf-8")
# From the scheduler's README, at the commit we use.
SCHEDULERS_QUESTION = """
SELECT count(*) FROM jobs
WHERE status IN ('PENDING', 'QUEUED')
   OR (status = 'RETRY_WAIT' AND next_attempt_at <= clock_timestamp())
   OR (status = 'RUNNING' AND lease_expires_at <= clock_timestamp());
"""

PUSH = Push("octo/app", "a" * 40)


def _settings(address: str) -> Settings:
    return Settings(database_url=SecretStr(address), _env_file=None)


def _as(address: str, command: str) -> list[tuple[object, ...]]:
    with psycopg.connect(address.replace("+psycopg", "")) as connection:
        result = connection.execute(command.encode())
        return result.fetchall() if result.description else []


def _save(address: str, push: Push = PUSH) -> bool:
    async def save() -> bool:
        jobs = Jobs(address)
        try:
            return await jobs.save(push)
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        return runner.run(save())


def _ready(address: str) -> bool:
    async def ready() -> bool:
        jobs = Jobs(address)
        try:
            return await jobs.ready()
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        return runner.run(ready())


async def _done(payload: dict[str, JsonValue], attempt: int) -> dict[str, JsonValue]:
    return {"done": True}


async def _crash(payload: dict[str, JsonValue], attempt: int) -> dict[str, JsonValue]:
    raise RuntimeError


def test_every_user_can_do_its_own_work(address_of: Callable[[str], str], sql: Sql) -> None:
    assert _save(address_of("website"))
    assert not _save(address_of("lookout"))  # the same job
    assert _save(address_of("lookout"), Push("octo/app", "b" * 40))
    assert _as(address_of("keda"), QUESTION) == [(2,)]

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        runner.run(
            run_worker(_settings(address_of("worker")), handlers={"scan_commit": _done}, drain=True)
        )
    assert sql("SELECT DISTINCT status FROM jobs") == [{"status": "SUCCEEDED"}]
    assert _as(address_of("keda"), QUESTION) == [(0,)]


def test_the_worker_may_also_write_down_failed_and_lost_attempts(
    address_of: Callable[[str], str], sql: Sql
) -> None:
    _save(address_of("website"))
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        worker = _settings(address_of("worker"))
        runner.run(run_worker(worker, handlers={"scan_commit": _crash}, drain=True))
        assert sql("SELECT status FROM jobs") == [{"status": "RETRY_WAIT"}]
        # As if a worker had taken it and died.
        sql(
            "UPDATE jobs SET status = 'RUNNING', next_attempt_at = NULL, attempt_count = 2,"
            " claim_token = gen_random_uuid(), started_at = now() - interval '9 minutes',"
            " lease_expires_at = now() - interval '4 minutes'"
        )
        sql(
            "INSERT INTO job_attempts (job_id, attempt_number, claim_token, started_at)"
            " SELECT id, 2, claim_token, started_at FROM jobs"
        )
        runner.run(run_worker(worker, handlers={"scan_commit": _done}, drain=True))
    assert sql("SELECT error_info->>'code' AS code FROM jobs") == [{"code": "worker_lost"}]


CHANGES = [
    "UPDATE jobs SET priority = 1",
    "DELETE FROM jobs",
    "TRUNCATE jobs CASCADE",
    "DROP TABLE jobs",
    "ALTER TABLE jobs ADD x int",
    "CREATE TABLE more (x int)",
    "CREATE TEMPORARY TABLE more (x int)",
    "UPDATE alembic_version SET version_num = 'x'",
    "GRANT ALL ON jobs TO PUBLIC",
    "CREATE ROLE another",
    "INSERT INTO jobs (id, type, payload) VALUES (gen_random_uuid(), 'x', '{}')",
]
READS = [
    "SELECT * FROM jobs",
    "SELECT payload FROM jobs",
    "SELECT result_metadata FROM jobs",
    "SELECT * FROM job_attempts",
    "SELECT * FROM dispatch_outbox",
    "SELECT * FROM pg_authid",
]


@pytest.mark.parametrize("command", CHANGES + READS)
def test_keda_can_only_count(address_of: Callable[[str], str], sql: Sql, command: str) -> None:
    _save(address_of("website"))
    before = sql("SELECT * FROM jobs")
    with pytest.raises(InsufficientPrivilege):
        _as(address_of("keda"), command)
    assert sql("SELECT * FROM jobs") == before


@pytest.mark.parametrize("user", ["website", "lookout", "worker"])
@pytest.mark.parametrize("command", CHANGES[1:8] + CHANGES[9:10] + READS[5:])
def test_the_programs_cannot_delete_or_change_tables(
    address_of: Callable[[str], str], user: str, command: str
) -> None:
    with pytest.raises(InsufficientPrivilege):
        _as(address_of(user), command)


def test_only_the_worker_may_change_a_job(
    address_of: Callable[[str], str],
) -> None:
    for user in ("website", "lookout"):
        with pytest.raises(InsufficientPrivilege):
            _as(address_of(user), CHANGES[0])
        with pytest.raises(InsufficientPrivilege):
            _as(address_of(user), "SELECT * FROM job_attempts")
    _as(address_of("worker"), CHANGES[0])


def test_the_worker_may_save_repairs(address_of: Callable[[str], str], sql: Sql) -> None:
    async def save() -> list[int]:
        jobs = Jobs(address_of("worker"))
        try:
            files = [".github/workflows/ci.yml", ".github/workflows/ci.yaml"]
            return [await jobs.save_repairs(PUSH, "unpinned-action", files) for _ in range(2)]
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        assert runner.run(save()) == [2, 0]  # the second time, they are already there
    assert _as(address_of("keda"), QUESTION) == [(2,)]
    [job] = sql("SELECT type, payload FROM jobs WHERE payload->>'file' LIKE '%ci.yml'")
    assert job == {
        "type": "repair_file",
        "payload": {
            "project": "octo/app",
            "commit": "a" * 40,
            "problem": "unpinned-action",
            "file": ".github/workflows/ci.yml",
        },
    }


def test_a_second_setup_takes_back_a_right_and_changes_the_password(
    address_of: Callable[[str], str], database_url: str, sql: Sql
) -> None:
    sql("GRANT ALL ON jobs TO keda")
    old = address_of("website")
    set_up(_settings(database_url), USERS | {"website": "n" * 40})
    with pytest.raises(InsufficientPrivilege):
        _as(address_of("keda"), CHANGES[0])
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        _as(old, "SELECT 1")


def test_the_password_is_scrambled_before_the_database_sees_it(
    address_of: Callable[[str], str], sql: Sql
) -> None:
    rows = sql("SELECT rolpassword FROM pg_authid WHERE rolname = 'keda'")
    assert str(rows[0]["rolpassword"]).startswith("SCRAM-SHA-256$")


def test_the_website_notices_whether_it_could_save(
    address_of: Callable[[str], str], sql: Sql, caplog: pytest.LogCaptureFixture
) -> None:
    assert _ready(address_of("website"))
    assert not _ready(address_of("keda"))
    assert not _ready(address_of("website").replace("made-up", "wrong"))
    assert "made-up" not in caplog.text
    assert sql("SELECT * FROM jobs") == []


# When does the worker start?


# A job saved for later counts when its time has come. KEDA sees `ready_at`, which for such a job is
# the time it was saved for. So KEDA needs no new right.
DUE_LATER = "OR (status = 'SCHEDULED' AND ready_at <= clock_timestamp())"


def test_the_question_is_the_schedulers_with_a_brake() -> None:
    words = " ".join(SCHEDULERS_QUESTION.split()).removesuffix(";")
    start, condition = words.split(" WHERE ")
    first, rest = condition.split(" OR ", 1)
    ours = " ".join(QUESTION.split())
    assert ours == (
        f"{start} WHERE ({first} {DUE_LATER} OR {rest})"
        " AND ready_at > clock_timestamp() - interval '1 hour';"
    )


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("status = 'PENDING'", 1),
        ("status = 'PENDING', ready_at = now() - interval '59 minutes'", 1),
        # The brake: nobody could start for an hour.
        ("status = 'PENDING', ready_at = now() - interval '61 minutes'", 0),
        ("status = 'SUCCEEDED'", 0),
        # Saved for tomorrow: nothing to do yet. Then its time comes.
        ("status = 'SCHEDULED', scheduled_at = now() + '1 day', ready_at = now() + '1 day'", 0),
        (
            "status = 'SCHEDULED', scheduled_at = now() - '1 s'::interval,"
            " ready_at = now() - '1 s'::interval",
            1,
        ),
        ("status = 'FAILED'", 0),
        ("status = 'RETRY_WAIT', attempt_count = 1, next_attempt_at = now() + '1 minute'", 0),
        ("status = 'RETRY_WAIT', attempt_count = 1, next_attempt_at = now() - '1 s'::interval", 1),
        (
            "status = 'RUNNING', claim_token = gen_random_uuid(), started_at = now(),"
            " lease_expires_at = now() + '1 minute'",
            0,
        ),
        (
            "status = 'RUNNING', claim_token = gen_random_uuid(),"
            " started_at = now() - '6 minutes'::interval,"
            " lease_expires_at = now() - '1 minute'::interval",
            1,
        ),
    ],
)
def test_only_jobs_that_can_start_now_start_a_worker(
    address_of: Callable[[str], str], sql: Sql, state: str, expected: int
) -> None:
    assert _as(address_of("keda"), QUESTION) == [(0,)]
    _save(address_of("website"))
    sql(f"UPDATE jobs SET {state}")
    assert _as(address_of("keda"), QUESTION) == [(expected,)]


def test_a_new_push_also_wakes_the_worker_for_the_stuck_job(
    address_of: Callable[[str], str], sql: Sql
) -> None:
    _save(address_of("website"))
    sql("UPDATE jobs SET ready_at = now() - interval '3 days'")
    assert _as(address_of("keda"), QUESTION) == [(0,)]
    _save(address_of("website"), Push("octo/app", "b" * 40))
    assert _as(address_of("keda"), QUESTION) == [(1,)]
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        worker = _settings(address_of("worker"))
        runner.run(run_worker(worker, handlers={"scan_commit": _done}, drain=True))
    assert sql("SELECT DISTINCT status FROM jobs") == [{"status": "SUCCEEDED"}]


def test_a_job_for_later_waits_then_the_worker_admits_and_does_it(
    address_of: Callable[[str], str], sql: Sql
) -> None:
    later = datetime.now(UTC) + timedelta(days=1)
    jobs = Jobs(address_of("worker"))
    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        try:
            assert runner.run(jobs.save_for_later(PUSH, "script-injection", "a.yml", later))
            assert not runner.run(jobs.save_for_later(PUSH, "script-injection", "a.yml", later))
            assert runner.run(jobs.admit_due()) == 0
            assert _as(address_of("keda"), QUESTION) == [(0,)]

            sql(
                "UPDATE jobs SET scheduled_at = now() - interval '1 s',"
                " ready_at = now() - interval '1 s'"
            )
            assert _as(address_of("keda"), QUESTION) == [(1,)]
            assert runner.run(jobs.admit_due()) == 1
        finally:
            runner.run(jobs.close())
        worker = _settings(address_of("worker"))
        runner.run(run_worker(worker, handlers={"repair_file": _done}, drain=True))
    assert sql("SELECT status, payload FROM jobs") == [
        {
            "status": "SUCCEEDED",
            "payload": {
                "project": "octo/app",
                "commit": "a" * 40,
                "problem": "script-injection",
                "file": "a.yml",
            },
        }
    ]


# The settings and the command


def _variables() -> dict[str, str]:
    found = {
        name: f"postgresql+psycopg://{user}:{USERS[user]}@db-host/jobs"
        for user, name in ADDRESS_VARIABLES.items()
    }
    return found | {"KEDA_DATABASE_PASSWORD": USERS["keda"]}


def test_the_passwords_come_from_the_programs_settings() -> None:
    assert passwords(_variables()) == USERS


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("WORKER_DATABASE_URL", "", "WORKER_DATABASE_URL is missing"),
        ("WORKER_DATABASE_URL", "private nonsense", "WORKER_DATABASE_URL is missing or not"),
        ("WORKER_DATABASE_URL", "postgresql://keda:private@h/d", "belong to the user worker"),
        ("WORKER_DATABASE_URL", "postgresql://worker:private@h/d", "of worker is missing or too"),
        ("WORKER_DATABASE_URL", "postgresql://worker@h/d", "of worker is missing or too short"),
        ("KEDA_DATABASE_PASSWORD", "", "of keda is missing or too short"),
        ("KEDA_DATABASE_PASSWORD", USERS["worker"], "password of its own"),
    ],
)
def test_a_wrong_setting_is_named_but_not_shown(name: str, value: str, problem: str) -> None:
    with pytest.raises(InvalidSetup, match=problem) as raised:
        passwords(_variables() | {name: value})
    assert "private" not in str(raised.value)


def _command(**variables: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "workflow_fixer.bot.database"],
        env=os.environ | _variables() | variables,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_command(address_of: Callable[[str], str], database_url: str) -> None:
    result = _command(DATABASE_URL=database_url)
    assert result.returncode == 0, result.stderr
    assert "Users: website, lookout, worker, keda." in result.stderr
    assert "made-up" not in result.stderr + result.stdout


@pytest.mark.parametrize(
    "variables",
    [
        {"DATABASE_URL": "postgresql+psycopg://db-admin:private@127.0.0.1:1/jobs"},
        {"DATABASE_URL": "mysql://db-admin:private@127.0.0.1/jobs"},
        {"DATABASE_URL": ""},
        {"KEDA_DATABASE_PASSWORD": "private"},
    ],
)
def test_the_command_fails_without_showing_secrets(variables: dict[str, str]) -> None:
    result = _command(**variables)
    assert result.returncode == 1
    assert "The database can't be set up: " in result.stderr
    for private in ("private", "made-up", "db-admin", "127.0.0.1", "Traceback"):
        assert private not in result.stderr + result.stdout
