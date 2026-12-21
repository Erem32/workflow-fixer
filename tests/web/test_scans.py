import asyncio
import threading

import pytest

from workflow_fixer.web import scans as module
from workflow_fixer.web.scans import MAX_SCANS_PER_HOUR, Refused, Scans, in_words


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeScan:
    """Remembers what was scanned. Each scan takes long enough for others to come in."""

    def __init__(self, status: int = 200, body: bytes = b"report") -> None:
        self.status = status
        self.body = body
        self.scanned: list[str] = []
        self.go = threading.Event()
        self.go.set()

    def __call__(self, project: str) -> tuple[int, bytes]:
        self.scanned.append(project)
        self.go.wait(10)
        return self.status, self.body


def _ask(scans: Scans, *projects: str) -> list[bytes]:
    async def ask() -> list[bytes]:
        return [(await scans.answer(project))[0].body for project in projects]

    return asyncio.run(ask())


def test_an_answer_is_remembered_for_ten_minutes() -> None:
    scan, clock = FakeScan(), Clock()
    scans = Scans(scan, clock=clock)

    _ask(scans, "Some/Project", "some/project", "SOME/PROJECT", "some/other")
    assert scan.scanned == ["Some/Project", "some/other"]
    clock.now = 599
    _ask(scans, "some/project")
    assert len(scan.scanned) == 2
    clock.now = 600
    _ask(scans, "some/project")
    assert len(scan.scanned) == 3


@pytest.mark.parametrize(("status", "times"), [(404, 1), (413, 1), (502, 2), (503, 2)])
def test_only_errors_that_would_stay_the_same_are_remembered(status: int, times: int) -> None:
    scan = FakeScan(status)
    _ask(Scans(scan), "some/project", "some/project")
    assert len(scan.scanned) == times


def test_many_requests_at_once_for_one_project_need_one_scan() -> None:
    scan = FakeScan()
    scan.go.clear()
    scans = Scans(scan)

    async def ask() -> list[bytes]:
        tasks = [asyncio.create_task(scans.answer(name)) for name in ["a/b", "A/B"] * 25]
        await asyncio.sleep(0)
        tasks[0].cancel()  # the first visitor leaves, the others still get the answer
        await asyncio.sleep(0)
        scan.go.set()
        answers = await asyncio.gather(*tasks, return_exceptions=True)
        assert isinstance(answers[0], asyncio.CancelledError)
        return [answer[0].body for answer in answers if not isinstance(answer, BaseException)]

    assert asyncio.run(ask()) == [b"report"] * 49
    assert len(scan.scanned) == 1


def test_the_hourly_limit_is_for_real_scans_of_everybody() -> None:
    scan, clock = FakeScan(), Clock()
    scans = Scans(scan, clock=clock)
    _ask(scans, *(f"a/{number}" for number in range(MAX_SCANS_PER_HOUR)))
    assert MAX_SCANS_PER_HOUR == 300

    with pytest.raises(Refused, match="300 checks for this hour. Try again in about 60") as caught:
        _ask(scans, "one/more")

    assert (caught.value.status, caught.value.retry_after) == (429, 3600)
    assert _ask(scans, "a/0") == [b"report"], "remembered answers still work"
    clock.now = 3600
    assert _ask(scans, "one/more") == [b"report"]


def test_the_remembered_answers_have_a_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MAX_REMEMBERED_BYTES", 25)
    scan = FakeScan(body=b"0123456789")
    scans = Scans(scan)

    _ask(scans, "a/1", "a/2", "a/3")  # no room for a/1 any more
    _ask(scans, "a/3", "a/2")
    assert len(scan.scanned) == 3
    _ask(scans, "a/1")
    assert len(scan.scanned) == 4

    scan.body = b"x" * 26
    assert _ask(scans, "a/big") == [scan.body], "too big to remember, but still answered"


def test_a_crash_does_not_block_the_project() -> None:
    def crash(project: str) -> tuple[int, bytes]:
        raise RuntimeError("a mistake in a rule")

    scans = Scans(crash)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="a mistake"):
            _ask(scans, "some/project")


@pytest.mark.parametrize(
    ("seconds", "words"),
    [
        (0.2, "in 1 second"),
        (49.1, "in 50 seconds"),
        (90, "in 90 seconds"),
        (91, "in about 2 minutes"),
        (3600, "in about 60 minutes"),
    ],
)
def test_the_wait_in_words(seconds: float, words: str) -> None:
    assert in_words(seconds) == words
