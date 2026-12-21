"""Saves the bot's jobs in the scheduler's database.

This is the only file that needs the scheduler, and the website only loads it when the bot is
switched on.
"""

import asyncio
import hashlib
import logging
import math
import time
from collections.abc import Iterable, Mapping
from datetime import datetime

from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.database import Database
from distributed_cloud_scheduler.idempotency import IdempotencyConflict
from distributed_cloud_scheduler.jobs import JobCreate, create_or_replay_job
from distributed_cloud_scheduler.scheduler import schedule_due
from pydantic import SecretStr, ValidationError
from sqlalchemy import text

from workflow_fixer.bot.messages import DATABASE_VARIABLE, Push

SCAN_COMMIT = "scan_commit"
REPAIR_FILE = "repair_file"
# The most the scheduler allows. With the pauses in bot/worker.py, the attempts cover more than an
# hour. GitHub's limit for requests starts again every hour.
MAX_ATTEMPTS = 20

# GitHub waits 10 seconds for our answer.
TIME_LIMIT_SECONDS = 8.0

# Can this user save a job? It also fails if a table is missing, and it saves nothing.
_MAY_SAVE = text(
    "SELECT has_table_privilege('jobs', 'INSERT')"
    " AND has_table_privilege('dispatch_outbox', 'INSERT')"
)
# So often at most we ask. Otherwise strangers could keep the database busy.
ASK_AGAIN_SECONDS = 30.0

_log = logging.getLogger(__name__)


class InvalidDatabase(Exception):
    """The database's address can't be used. The message says why, without the address."""


class NotSaved(Exception):
    """The database didn't take the job. Sending the message again is safe."""


class Jobs:
    """One connection pool for as long as the website runs. At the end: `await close()`."""

    def __init__(self, database_url: str) -> None:
        try:
            # _env_file=None: a file that happens to lie in the current folder changes nothing.
            settings = Settings(database_url=SecretStr(database_url), _env_file=None)
        except ValidationError as error:
            raise InvalidDatabase(
                f"{DATABASE_VARIABLE} can't be used: {settings_problems(error)}"
            ) from None
        self._database = Database(settings)
        self._one_at_a_time = asyncio.Lock()
        self._asked_at = -math.inf
        self._ready = False

    async def save(self, push: Push) -> bool:
        """Save one job for this commit. False means that it was already there."""
        return await self._save(SCAN_COMMIT, push, {})

    async def save_repairs(self, push: Push, problem: str, files: Iterable[str]) -> int:
        """Save one job for each file with this kind of problem. How many are new?

        The commit belongs to the key: the next push may ask again, for example because the old
        line has come back.
        """
        new = 0
        for file in files:
            new += await self._save(REPAIR_FILE, push, {"problem": problem, "file": file})
        return new

    async def save_for_later(self, push: Push, problem: str, file: str, at: datetime) -> bool:
        """The same repair once more, but only from `at` on. Used when today's AI calls are gone.

        The time belongs to the key: the same file waits only once for the same day.
        """
        more = {"problem": problem, "file": file}
        return await self._save(REPAIR_FILE, push, more, at)

    async def save_for_google(
        self, push: Push, problem: str, file: str, at: datetime, waited: int
    ) -> bool:
        """The same repair once more from `at` on, because Google was busy. It waits for the
        `waited`th time. The number belongs to the key instead of the time: if a worker dies right
        after saving, the next one doesn't save a second job for a slightly later time.
        """
        more: dict[str, str | int] = {"problem": problem, "file": file, "waited": waited}
        return await self._save(REPAIR_FILE, push, more, at, key=("google", str(waited)))

    async def admit_due(self) -> int:
        """Jobs saved for later whose time has come become normal jobs. How many?

        The scheduler's own step. Our worker does it when it starts, KEDA wakes it for them.
        """
        return await schedule_due(self._database)

    async def _save(
        self,
        kind: str,
        push: Push,
        more: Mapping[str, str | int],
        at: datetime | None = None,
        key: Iterable[str] = (),
    ) -> bool:
        job = JobCreate(
            type=kind,
            payload={"project": push.project, "commit": push.commit, **more},
            max_attempts=MAX_ATTEMPTS,
            scheduled_at=at,
        )
        when = [*key] or ([at.isoformat()] if at else [])
        what = [str(value) for name, value in more.items() if name != "waited"]
        job_key = _key(kind, push.project, push.commit, *what, *when)
        try:
            async with asyncio.timeout(TIME_LIMIT_SECONDS), self._database.session_factory() as db:
                return (await create_or_replay_job(db, job, idempotency_key=job_key)).created
        except IdempotencyConflict:
            # Saved by an older version of this program, for example with other MAX_ATTEMPTS.
            return False
        except Exception as error:
            _log.error("The job wasn't saved: %s", kind_of(error))
            raise NotSaved from None

    async def ready(self) -> bool:
        """Could a job be saved right now? The answer is remembered for a moment."""
        async with self._one_at_a_time:
            if time.monotonic() - self._asked_at >= ASK_AGAIN_SECONDS:
                self._ready = await self._may_save()
                self._asked_at = time.monotonic()
            return self._ready

    async def _may_save(self) -> bool:
        try:
            async with asyncio.timeout(TIME_LIMIT_SECONDS), self._database.session_factory() as db:
                return bool(await db.scalar(_MAY_SAVE))
        except Exception as error:
            _log.error("The database can't be used: %s", kind_of(error))
            return False

    async def close(self) -> None:
        await self._database.dispose()


def settings_problems(error: ValidationError) -> str:
    """What is wrong with the settings, without showing their values."""
    return "; ".join(problem["msg"] for problem in error.errors(include_input=False))


def kind_of(error: Exception) -> str:
    """Only the kind of error: its text can contain the database's address and the data."""
    return type(getattr(error, "orig", None) or error).__name__


def _key(kind: str, *parts: str) -> str:
    """The same parts always give the same key. Hashed, because a key can't contain a `/`."""
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()
    return f"{kind}:{digest}"
