"""Compares two versions of a workflow: as findings, and as data. Shared by every kind of check."""

from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from workflow_fixer.locate import Script
from workflow_fixer.models import Finding


def finding_reasons(
    old: list[Finding], new: list[Finding], findings: Sequence[Finding]
) -> Iterator[str]:
    """Check 2: these problems are gone, and there is no new one."""
    left = Counter(old) - Counter(findings)
    for finding in Counter(new) - left:
        kind = "is still there" if finding in findings else "is new"
        yield f"a problem {kind}: {finding.message}"


def differences(
    old: Any, new: Any, path: tuple[str, ...]
) -> Iterator[tuple[tuple[str, ...], Any, Any]]:
    if type(old) is not type(new):  # in Python, 1 == True and 1 == 1.0
        yield path, old, new
    elif isinstance(old, dict):
        # The order counts too: GitHub shows jobs and settings in it.
        if [(type(key), key) for key in old] != [(type(key), key) for key in new]:
            yield path, old, new
            return
        for key in old:
            yield from differences(old[key], new[key], (*path, str(key)))
    elif isinstance(old, list):
        if len(old) != len(new):
            yield path, old, new
            return
        for number, (one, other) in enumerate(zip(old, new, strict=True), start=1):
            yield from differences(one, other, (*path, str(number)))
    elif repr(old) != repr(new):  # repr, because "not a number" isn't even equal to itself
        yield path, old, new


@dataclass(frozen=True)
class Allowed:
    """`before[start:end]` may become something else. `accept(after, at)` looks at the new text
    there and says where the new part ends. None means that this isn't allowed."""

    start: int
    end: int
    accept: Callable[[str, int], int | None]


def only_these_places(before: str, after: str, allowed: Sequence[Allowed], what: str) -> list[str]:
    """All other characters are the same.

    We walk through both texts. At an allowed place, only what it accepts may stand there.
    Everywhere else both texts must be equal. `what` names the places for the reader.
    """
    done, at = 0, 0
    for place in sorted(allowed, key=lambda place: (place.start, place.end)):
        gap = before[done : place.start]
        if place.start < done or not after.startswith(gap, at):
            return [_changed(before, after, what)]
        end = place.accept(after, at + len(gap))
        if end is None:
            return [_changed(before, after, what)]
        done, at = place.end, end
    if after[at:] != before[done:]:
        return [_changed(before, after, what)]
    return []


def new_script_at(old: Script, new: Script, newline: str) -> Allowed:
    """Where `run` stood, the new script stands, with the file's own line endings."""

    def accept(after: str, at: int) -> int | None:
        lines = after[new.start : new.end].replace(newline, "")
        return new.end if at == new.start and not set(lines) & {"\r", "\n"} else None

    return Allowed(old.start, old.end, accept)


def _changed(before: str, after: str, what: str) -> str:
    old, new = before.splitlines(), after.splitlines()
    for number, (one, other) in enumerate(zip(old, new, strict=False), start=1):
        if one != other:
            return f"more than {what} has changed, see line {number}"
    return f"more than {what} has changed, near the end"
