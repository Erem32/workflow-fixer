"""Runs the scans: a few at a time, each project only once, and remembers the answers.

Everything except the scan itself runs in the server's one main thread, so no locks are needed.
"""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from workflow_fixer.web.visitors import Limit

REMEMBER_SECONDS = 600
MAX_REMEMBERED_BYTES = 32_000_000
MAX_SCANS_PER_HOUR = 300
# Each one can download for 10 seconds and then keep the processor busy for several more.
MAX_AT_ONCE = 8


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes
    made_at: float


class Refused(Exception):
    """No scan now. The message is for the visitor."""

    def __init__(self, message: str, *, status: int, retry_after: float) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class Scans:
    def __init__(
        self,
        scan: Callable[[str], tuple[int, bytes]],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`scan` gets a project and returns status code and answer. It may take long."""
        self._scan = scan
        self._clock = clock
        self._hour = Limit(MAX_SCANS_PER_HOUR, 3600, clock=clock)
        self._remembered: OrderedDict[str, Answer] = OrderedDict()  # oldest first
        self._running: dict[str, asyncio.Task[Answer]] = {}
        self._threads = ThreadPoolExecutor(MAX_AT_ONCE, thread_name_prefix="scan")

    async def answer(self, project: str) -> tuple[Answer, int]:
        """The answer for `owner/name`, and how many seconds old it is."""
        key = project.lower()  # GitHub doesn't care about capital letters either
        self._forget_old()
        if saved := self._remembered.get(key):
            return saved, int(self._clock() - saved.made_at)
        if key not in self._running:
            self._running[key] = self._start(key, project)
        # If this visitor leaves, the scan goes on for the others.
        return await asyncio.shield(self._running[key]), 0

    def _start(self, key: str, project: str) -> asyncio.Task[Answer]:
        if len(self._running) >= MAX_AT_ONCE:
            raise Refused(
                "Many projects are being checked right now. Try again in a few seconds.",
                status=503,
                retry_after=10,
            )
        if wait := self._hour.seconds_to_wait("everyone"):
            raise Refused(
                f"This website has used up its {MAX_SCANS_PER_HOUR} checks for this hour. "
                f"Try again {in_words(wait)}.",
                status=429,
                retry_after=wait,
            )
        return asyncio.create_task(self._run(key, project))

    async def _run(self, key: str, project: str) -> Answer:
        try:
            loop = asyncio.get_running_loop()
            status, body = await loop.run_in_executor(self._threads, self._scan, project)
            answer = Answer(status, body, self._clock())
            if status < 500:  # the others say "try again later", so that must be possible
                self._remember(key, answer)
            return answer
        finally:
            del self._running[key]

    def _remember(self, key: str, answer: Answer) -> None:
        self._remembered[key] = answer
        while sum(len(saved.body) for saved in self._remembered.values()) > MAX_REMEMBERED_BYTES:
            self._remembered.popitem(last=False)

    def _forget_old(self) -> None:
        while self._remembered:
            key, oldest = next(iter(self._remembered.items()))
            if oldest.made_at > self._clock() - REMEMBER_SECONDS:
                return
            del self._remembered[key]


def in_words(seconds: float) -> str:
    """59.2 -> "in 60 seconds", 600 -> "in about 10 minutes"."""
    if seconds <= 90:
        whole = max(1, -int(-seconds // 1))
        return "in 1 second" if whole == 1 else f"in {whole} seconds"
    return f"in about {-int(-seconds // 60)} minutes"
