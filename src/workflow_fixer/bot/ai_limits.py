"""The AI's limits, in the database, so that every worker sees the same: a switch, a daily number of
calls for everything together, and the saved answers.

    python -m workflow_fixer.bot.ai_limits show
    python -m workflow_fixer.bot.ai_limits on 30     on, with at most 30 calls a day
    python -m workflow_fixer.bot.ai_limits off

It needs the database's address in DATABASE_URL. Switching needs the user that owns the tables, the
one of `bot/database.py`. The worker may only read the switch.
"""

import json
import logging
import os
import sys
import threading
import time as clocks
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from types import TracebackType
from typing import Self

import psycopg
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from workflow_fixer.bot.jobs import kind_of
from workflow_fixer.bot.messages import DATABASE_VARIABLE
from workflow_fixer.llm_client import Answer, RequestFields, SwitchedOff, UsedUpToday

# Run by bot/database.py, as the owner. Repeating it changes nothing. The switch starts off, and no
# deploy ever changes it: only the command above does.
TABLES = """
CREATE TABLE IF NOT EXISTS ai_switch (
    only_row boolean PRIMARY KEY DEFAULT true CHECK (only_row),
    switched_on boolean NOT NULL DEFAULT false,
    calls_per_day integer NOT NULL DEFAULT 0 CHECK (calls_per_day BETWEEN 0 AND 1000)
);
INSERT INTO ai_switch DEFAULT VALUES ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS ai_calls (
    day date PRIMARY KEY,
    calls integer NOT NULL CHECK (calls >= 0)
);
CREATE TABLE IF NOT EXISTS ai_answers (
    question char(64) PRIMARY KEY,
    request jsonb NOT NULL,
    answer text NOT NULL,
    model_version text NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now()
);
"""

MOST_CALLS_PER_DAY = 1000

# Google's day starts at midnight Pacific time: 08:00 UTC in winter, 07:00 in summer. Ours always
# starts at 08:00 UTC, so it never begins before Google's. Python and SQL count days the same way.
DAY_STARTS = timedelta(hours=8)
_TODAY = "((clock_timestamp() AT TIME ZONE 'UTC') - interval '8 hours')::date"
# A job that waits for tomorrow starts a few minutes after the new day.
WAIT_UNTIL = time(8, 5, tzinfo=UTC)

# One statement, so that two workers can't both take the last call. No row back means no.
_TAKE = f"""
INSERT INTO ai_calls AS used (day, calls)
SELECT {_TODAY}, 1 FROM ai_switch WHERE switched_on AND calls_per_day > 0
ON CONFLICT (day) DO UPDATE SET calls = used.calls + 1
WHERE used.calls < (SELECT calls_per_day FROM ai_switch WHERE switched_on)
RETURNING calls
"""

_log = logging.getLogger(__name__)


class Pace:
    """Keeps some seconds between the starts of two calls, also when several jobs come one after
    another. Google's free plan allows 5 calls a minute. 13 seconds apart, there are never more."""

    def __init__(
        self,
        seconds: float = 13.0,
        clock: Callable[[], float] = clocks.monotonic,
        sleep: Callable[[float], None] = clocks.sleep,
    ) -> None:
        self.seconds = seconds
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._one_at_a_time = threading.Lock()

    def wait(self) -> None:
        with self._one_at_a_time:
            if (missing := self._next - self._clock()) > 0:
                self._sleep(missing)
            self._next = self._clock() + self.seconds


class InvalidLimits(Exception):
    """The database's address or the command can't be used. The message never shows the address."""


@dataclass(frozen=True)
class Switch:
    on: bool
    calls_per_day: int
    calls_today: int

    def __str__(self) -> str:
        if not self.on:
            return f"The AI is off. Calls today: {self.calls_today}."
        return f"The AI is on: {self.calls_per_day} calls a day, {self.calls_today} used today."


def tomorrow(now: datetime) -> datetime:
    """When a job that met today's limit starts again."""
    today = (now.astimezone(UTC) - DAY_STARTS).date()
    return datetime.combine(today + timedelta(days=1), WAIT_UNTIL)


def plain_address(database_url: str) -> str:
    """The scheduler's address (`postgresql+psycopg://...`) in the form psycopg itself takes."""
    try:
        url = make_url(database_url)
    except (ArgumentError, ValueError):
        raise InvalidLimits(f"{DATABASE_VARIABLE} is missing or not an address") from None
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


class AILimits:
    """One connection for one job. Use it with `with`.

    It is the `Budget` and the `Memory` of `llm_client`: it allows each new call, and keeps answers.
    """

    def __init__(self, database_url: str) -> None:
        self._address = plain_address(database_url)
        self._connection: psycopg.Connection | None = None

    def __repr__(self) -> str:
        return "AILimits(<address hidden>)"

    def __enter__(self) -> Self:
        self._connection = psycopg.connect(self._address, autocommit=True, connect_timeout=10)
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    @property
    def _db(self) -> psycopg.Connection:
        if self._connection is None:
            raise RuntimeError("use AILimits with `with`")
        return self._connection

    def switch(self) -> Switch:
        row = self._db.execute(
            f"SELECT switched_on, calls_per_day,"
            f" (SELECT coalesce(max(calls), 0) FROM ai_calls WHERE day = {_TODAY})"
            f" FROM ai_switch"
        ).fetchone()
        if row is None:  # somebody has deleted the row: then it is off
            return Switch(False, 0, 0)
        return Switch(bool(row[0]), int(row[1]), int(row[2]))

    def take(self) -> None:
        """One more call for today, counted before sending. Or SwitchedOff, UsedUpToday."""
        if self._db.execute(_TAKE).fetchone() is not None:
            return
        if not self.switch().on:
            raise SwitchedOff("the AI is switched off, nothing sent")
        raise UsedUpToday("today's calls are used up, nothing sent")

    def load(self, key: str) -> Answer | None:
        row = self._db.execute(
            "SELECT answer, model_version FROM ai_answers WHERE question = %s", [key]
        ).fetchone()
        return Answer(text=row[0], model_version=row[1]) if row else None

    def save(self, key: str, fields: RequestFields, answer: Answer) -> None:
        """Raises ValueError for text that PostgreSQL can't keep exactly."""
        request = json.dumps(fields, ensure_ascii=False)
        texts = (request, answer.text, answer.model_version)
        if any("\x00" in text or "\\u0000" in text for text in texts):
            raise ValueError("the text contains a NUL character")
        for text in texts:
            text.encode("utf-8")  # half an emoji raises here, before anything is written
        # If two workers ask the same at once, the first answer stays.
        self._db.execute(
            "INSERT INTO ai_answers (question, request, answer, model_version)"
            " VALUES (%s, %s, %s, %s) ON CONFLICT (question) DO NOTHING",
            [key, request, answer.text, answer.model_version],
        )

    def set_switch(self, on: bool, calls_per_day: int) -> None:
        if not 0 <= calls_per_day <= MOST_CALLS_PER_DAY:
            raise InvalidLimits(f"calls per day must be between 0 and {MOST_CALLS_PER_DAY}")
        self._db.execute(
            "INSERT INTO ai_switch (only_row, switched_on, calls_per_day) VALUES (true, %s, %s)"
            " ON CONFLICT (only_row) DO UPDATE"
            " SET switched_on = excluded.switched_on, calls_per_day = excluded.calls_per_day",
            [on, calls_per_day],
        )


def command(arguments: list[str], database_url: str) -> str:
    """What the command line asks for. Returns the new state in words."""
    match arguments:
        case ["show"]:
            change = None
        case ["off"]:
            change = (False, 0)
        case ["on", number] if number.isdigit():
            change = (True, int(number))
        case _:
            raise InvalidLimits("use: show | on <calls per day> | off")
    with AILimits(database_url) as limits:
        if change is not None:
            limits.set_switch(*change)
        return str(limits.switch())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        _log.info("%s", command(sys.argv[1:], os.environ.get(DATABASE_VARIABLE, "")))
    except InvalidLimits as error:
        _log.error("%s", error)
    except Exception as error:
        _log.error("The AI's limits can't be read or changed: %s", kind_of(error))
    else:
        return
    raise SystemExit(1)


if __name__ == "__main__":
    main()
