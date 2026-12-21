"""Repairs one kind of problem with the AI's help. The AI only suggests a few values. Our code
writes them into the file, and our plain check decides.

    text -> for each problem of this kind (at most 2):
              can it be repaired at all?  no -> reported, nothing sent
              question -> answer (JSON) -> written into the text -> checked
              refused -> the next question has the reasons, at most 3 tries
         -> all good ones together, checked once more

This file knows no kind of problem. What is special about one stands in a `Kind`: see
`script_repair.py`, `permissions_repair.py` and `artifact_repair.py`.
"""

import hashlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import yaml

from workflow_fixer.llm_client import (
    LLMBusy,
    LLMClient,
    LLMError,
    LLMRequest,
    LLMUnreachable,
    LLMUnusable,
    NoCallLeft,
    SwitchedOff,
    UsedUpToday,
)
from workflow_fixer.locate import CannotLocate
from workflow_fixer.models import Finding
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.ai_question import Earlier, secret_in
from workflow_fixer.repair.check import check
from workflow_fixer.repair.edit import Edit, apply
from workflow_fixer.repair.pin import RepairRefused

TRIES = 3
# More places in one pull request would be hard to read, and would need more calls.
MAX_PLACES = 2
# A try isn't started with less time left than this. A Gemini call takes at most 60 seconds.
SECONDS_FOR_A_TRY = 65.0


class Skipped(Exception):
    """This place stays as it is. The message says why."""


class Wrong(ValueError):
    """The answer can't be used. The AI gets the message and may try again."""


@dataclass(frozen=True)
class Suggestion:
    """One answer, ready to be written into the text and checked. The rest is for the reader."""

    edits: tuple[Edit, ...]
    line: int  # where it begins in the old file
    added: tuple[tuple[str, str], ...]  # (name, value)
    removed: tuple[str, ...] = ()  # what stood there before
    rewritten: tuple[str, ...] = ()  # changed lines of scripts: "- old", "+ new"


@dataclass(frozen=True)
class Task:
    """One place the AI may repair: how to ask, and how to read the answer.

    `read` raises Wrong if the next try can be better, and Skipped if it can't.
    """

    question: Callable[[Sequence[Earlier]], LLMRequest]
    read: Callable[[str], Suggestion]


@dataclass(frozen=True)
class Kind:
    """What is special about one kind of problem. Both functions get the text, the same as data,
    and the finding. They raise Skipped or CannotLocate if this place isn't for the AI."""

    rule_id: str
    mark: Callable[[str, Any, Finding], str]  # a fingerprint of the place, see `fingerprint`
    task: Callable[[str, Any, Finding], Task]


@dataclass(frozen=True)
class Repaired:
    """One repaired place, for the pull request's text."""

    job: str | None  # None: the whole file
    step: int | None  # None: the whole job
    line: int
    added: tuple[tuple[str, str], ...]
    tries: int
    mark: str
    removed: tuple[str, ...] = ()
    rewritten: tuple[str, ...] = ()


@dataclass(frozen=True)
class AIRepair:
    """`after` has passed every check. `problems` are the places that were left as they are."""

    after: str
    places: tuple[Repaired, ...]
    problems: tuple[str, ...]


def fingerprint(*parts: str) -> str:
    """The same place gives the same 16 characters. For "closing means no"."""
    text = "\n".join(parts)
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]


def read_json(answer: str, shape: str) -> dict[str, Any]:
    try:
        parsed = json.loads(answer)
    except (ValueError, RecursionError):
        parsed = None
    if not isinstance(parsed, dict):
        raise Wrong(f"the answer isn't JSON of the shape {shape}")
    return parsed


def line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _nothing(mark: str) -> bool:
    return False


def _forever() -> float:
    return math.inf


def repair_with_ai(
    kind: Kind,
    text: str,
    path: str,
    client: LLMClient,
    *,
    unwanted: Callable[[str], bool] = _nothing,
    time_left: Callable[[], float] = _forever,
) -> AIRepair:
    """Repair what can be repaired. Nothing is written to a file here.

    `unwanted` says for a place's mark that somebody doesn't want it repaired. Raises SwitchedOff,
    UsedUpToday, LLMBusy, LLMUnreachable and LLMUnusable for the caller to decide, and TimeoutError
    if no time is left for a try. Saved answers make the next attempt cheap.
    """
    findings = [f for f in scan(parse_workflow_text(text, path)) if f.rule_id == kind.rule_id]
    data = yaml.safe_load(text)
    problems: list[str] = []
    done: list[tuple[Finding, Repaired, tuple[Edit, ...]]] = []
    for number, finding in enumerate(findings):
        if number >= MAX_PLACES:
            problems.append(_problem(finding, f"Only {MAX_PLACES} places are repaired at once"))
            continue
        try:
            mark = kind.mark(text, data, finding)
            if unwanted(mark):
                raise Skipped("You closed a pull request that repaired it")
            task = kind.task(text, data, finding)
            suggestion, tries = _ask(text, finding, task, client, time_left)
        except (Skipped, CannotLocate) as reason:
            problems.append(_problem(finding, str(reason)))
            continue
        repaired = Repaired(
            finding.job_id,
            finding.step_index,
            suggestion.line,
            suggestion.added,
            tries,
            mark,
            suggestion.removed,
            suggestion.rewritten,
        )
        done.append((finding, repaired, suggestion.edits))

    if not done:
        return AIRepair(text, (), tuple(problems))
    after = apply(text, [edit for _, _, edits in done for edit in edits])
    if reasons := check(text, after, [finding for finding, _, _ in done]):
        raise RepairRefused(reasons)
    return AIRepair(after, tuple(repaired for _, repaired, _ in done), tuple(problems))


def _ask(
    text: str, finding: Finding, task: Task, client: LLMClient, time_left: Callable[[], float]
) -> tuple[Suggestion, int]:
    """The first suggestion that passes our check, and how many tries it took."""
    earlier: list[Earlier] = []
    for attempt in range(1, TRIES + 1):
        if time_left() < SECONDS_FOR_A_TRY:
            raise TimeoutError
        request = task.question(earlier)
        if secret_in(request.system + request.prompt):
            raise Skipped("The question would contain something like a secret, so it wasn't sent")
        try:
            reply = client.ask(request)
        except (SwitchedOff, UsedUpToday, LLMBusy, LLMUnreachable, LLMUnusable):
            raise
        except NoCallLeft as error:  # this job's own brake
            raise Skipped(str(error)) from None
        except LLMError as error:  # an empty, cut-off or blocked answer
            earlier.append(Earlier("", (f"there was no complete answer: {error}",)))
            continue
        try:
            suggestion = task.read(reply.text)
            reasons = check(text, apply(text, suggestion.edits), [finding])
        except Wrong as error:
            reasons = [str(error)]
        else:
            if not reasons:
                return suggestion, attempt
        earlier.append(Earlier(reply.text, tuple(reasons)))
    raise Skipped(
        f"The AI's answer was refused {TRIES} times. The last time: "
        + "; ".join(earlier[-1].reasons)
    )


def _problem(finding: Finding, reason: str) -> str:
    where = f"job {finding.job_id}" if finding.job_id is not None else "the whole file"
    if finding.step_index is not None:
        where += f", step {finding.step_index}"
    return f"{where}: {finding.message}. {reason}"
