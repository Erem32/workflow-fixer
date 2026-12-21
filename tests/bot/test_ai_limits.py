"""The AI's switch, daily count and saved answers, with a real PostgreSQL."""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime

import psycopg
import pytest
from psycopg.errors import InsufficientPrivilege

from workflow_fixer.bot import ai_limits
from workflow_fixer.bot.ai_limits import AILimits, InvalidLimits, Pace, command, tomorrow
from workflow_fixer.llm_client import (
    Answer,
    LLMRequest,
    NoCallLeft,
    SwitchedOff,
    UsedUpToday,
    request_fields,
)

type Sql = Callable[[str], list[dict[str, object]]]

FIELDS = request_fields(LLMRequest(system="Be brief.", prompt="Why?"))


@pytest.fixture
def worker(address_of: Callable[[str], str], sql: Sql) -> str:
    """The worker's address, with the AI's tables as a fresh setup leaves them."""
    sql("TRUNCATE ai_calls, ai_answers")
    sql("UPDATE ai_switch SET switched_on = false, calls_per_day = 0")
    return address_of("worker")


def test_the_ai_starts_switched_off_and_nothing_is_counted(worker: str, sql: Sql) -> None:
    with AILimits(worker) as limits:
        assert str(limits.switch()) == "The AI is off. Calls today: 0."
        with pytest.raises(SwitchedOff, match="switched off"):
            limits.take()

    assert sql("SELECT * FROM ai_calls") == []


def test_the_daily_number_counts_for_everything_together(
    worker: str, database_url: str, sql: Sql
) -> None:
    command(["on", "2"], database_url)
    with AILimits(worker) as one, AILimits(worker) as other:
        one.take()
        other.take()
        for limits in (one, other):
            with pytest.raises(UsedUpToday, match="used up"):
                limits.take()
        assert str(one.switch()) == "The AI is on: 2 calls a day, 2 used today."

    assert [row["calls"] for row in sql("SELECT calls FROM ai_calls")] == [2]


def test_two_workers_at_once_cannot_take_the_last_call_together(
    worker: str, database_url: str
) -> None:
    command(["on", "1"], database_url)
    results: list[str] = []
    start = threading.Barrier(8)

    def take() -> None:
        with AILimits(worker) as limits:
            start.wait()
            try:
                limits.take()
                results.append("yes")
            except NoCallLeft:
                results.append("no")

    threads = [threading.Thread(target=take) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sorted(results) == ["no"] * 7 + ["yes"]


def test_switching_off_stops_the_next_call_at_once(worker: str, database_url: str) -> None:
    command(["on", "30"], database_url)
    with AILimits(worker) as limits:
        limits.take()
        command(["off"], database_url)
        with pytest.raises(SwitchedOff, match="switched off"):
            limits.take()


def test_the_worker_may_not_switch_or_delete(worker: str) -> None:
    for statement in (
        "UPDATE ai_switch SET switched_on = true, calls_per_day = 1000",
        "DELETE FROM ai_calls",
        "DELETE FROM ai_answers",
        "UPDATE ai_answers SET answer = 'other'",
    ):
        address = worker.replace("+psycopg", "")
        with psycopg.connect(address) as connection, pytest.raises(InsufficientPrivilege):
            connection.execute(statement.encode())


def test_the_other_programs_see_nothing_of_the_ai(address_of: Callable[[str], str]) -> None:
    for user in ("website", "lookout", "keda"):
        for table in ("ai_switch", "ai_calls", "ai_answers"):
            address = address_of(user).replace("+psycopg", "")
            with psycopg.connect(address) as connection, pytest.raises(InsufficientPrivilege):
                connection.execute(f"SELECT * FROM {table}".encode())


def test_an_answer_is_saved_once_and_found_again(worker: str) -> None:
    with AILimits(worker) as limits:
        assert limits.load("a" * 64) is None
        limits.save("a" * 64, FIELDS, Answer("first", "gemini-x"))
        limits.save("a" * 64, FIELDS, Answer("second", "gemini-x"))  # two workers at once

        assert limits.load("a" * 64) == Answer("first", "gemini-x")


@pytest.mark.parametrize("text", ["\ud83d", "a\x00b"])
def test_text_that_postgresql_cannot_keep_is_a_value_error(worker: str, text: str) -> None:
    with AILimits(worker) as limits, pytest.raises(ValueError):
        limits.save("b" * 64, FIELDS, Answer(text, "gemini-x"))


def test_our_day_starts_when_googles_does_in_winter(worker: str) -> None:
    with psycopg.connect(worker.replace("+psycopg", "")) as connection:
        row = connection.execute(f"SELECT {ai_limits._TODAY}".encode()).fetchone()
    assert row is not None
    assert row[0] == (datetime.now(UTC) - ai_limits.DAY_STARTS).date()


@pytest.mark.parametrize(
    ("now", "starts_again"),
    [
        (datetime(2026, 12, 20, 7, 59, tzinfo=UTC), datetime(2026, 12, 20, 8, 5, tzinfo=UTC)),
        (datetime(2026, 12, 20, 8, 0, tzinfo=UTC), datetime(2026, 12, 21, 8, 5, tzinfo=UTC)),
        (datetime(2026, 12, 31, 23, 0, tzinfo=UTC), datetime(2027, 1, 1, 8, 5, tzinfo=UTC)),
    ],
)
def test_a_job_waits_until_the_next_day(now: datetime, starts_again: datetime) -> None:
    assert tomorrow(now) == starts_again


def test_the_command(worker: str, database_url: str) -> None:
    assert command(["on", "30"], database_url) == "The AI is on: 30 calls a day, 0 used today."
    assert command(["show"], worker) == "The AI is on: 30 calls a day, 0 used today."
    assert command(["off"], database_url) == "The AI is off. Calls today: 0."
    for wrong in ([], ["on"], ["on", "-1"], ["on", "1001"], ["maybe"]):
        with pytest.raises(InvalidLimits):
            command(wrong, database_url)


def test_the_command_fails_without_showing_the_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = "postgresql+psycopg://setup:very-secret-password@127.0.0.1:1/nothing"
    monkeypatch.setenv("DATABASE_URL", secret)
    monkeypatch.setattr("sys.argv", ["ai_limits", "show"])

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit):
        ai_limits.main()

    assert "can't be read or changed: OperationalError" in caplog.text
    assert "very-secret-password" not in caplog.text
    assert "very-secret-password" not in repr(AILimits(secret))


def test_never_more_than_five_calls_in_a_minute() -> None:
    now = [100.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    pace = Pace(clock=lambda: now[0], sleep=sleep)
    starts = []
    for work in (0.0, 5.0, 20.0, 1.0, 1.0, 1.0, 1.0):  # how long each call took
        pace.wait()
        starts.append(now[0])
        now[0] += work
    assert slept[:2] == [13.0, 8.0]
    for first, sixth in zip(starts, starts[5:], strict=False):
        assert sixth - first > 60
