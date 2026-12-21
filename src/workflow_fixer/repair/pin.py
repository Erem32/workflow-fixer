"""Pins actions: `actions/checkout@v4` -> `actions/checkout@3d3c42e... # v4`."""

from collections.abc import Callable
from dataclasses import dataclass

from workflow_fixer.github_files import Version, find_commits
from workflow_fixer.locate import CannotLocate, Place, place_of_uses
from workflow_fixer.models import Finding
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.check import check
from workflow_fixer.repair.edit import Edit, apply
from workflow_fixer.repair.uses import (
    comment_fits,
    has_version_comment,
    pinned,
    version_comment,
    version_of,
)
from workflow_fixer.rules.unpinned_action import RULE_ID


@dataclass(frozen=True)
class Change:
    line: int
    before: str  # for example actions/checkout@v4
    after: str


@dataclass(frozen=True)
class Repair:
    """`after` has passed every check. `problems` are the places that were left as they are."""

    after: str
    pinned: int
    problems: tuple[str, ...]
    changes: tuple[Change, ...] = ()


class RepairRefused(Exception):
    """Our own check said no to the repair."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("the repair was refused: " + "; ".join(reasons))
        self.reasons = reasons


def _nothing(value: str) -> bool:
    return False


def pin_actions(
    text: str,
    path: str,
    *,
    unwanted: Callable[[str], bool] = _nothing,
    access: str | None = None,
) -> Repair:
    """Pin everything that can be pinned safely. Nothing is written to a file here.

    `unwanted` says for a value such as `actions/checkout@v4` that somebody doesn't want it pinned.
    `access` is the bot's pass for asking GitHub.
    """
    found = [f for f in scan(parse_workflow_text(text, path)) if f.rule_id == RULE_ID]
    places: list[tuple[Finding, Place, Version]] = []
    problems: list[str] = []
    for finding in found:
        try:
            place = place_of_uses(text, finding)
            if unwanted(place.value):
                problems.append(_problem(finding, "You closed a pull request that pinned it"))
                continue
            places.append((finding, place, version_of(place.value)))
        except (CannotLocate, ValueError) as error:
            problems.append(_problem(finding, str(error)))

    answers = find_commits((version for _, _, version in places), access=access)
    edits: list[Edit] = []
    fixed: list[Finding] = []
    commits: dict[str, str] = {}
    changes: dict[int, Change] = {}
    for finding, place, version in places:
        answer = answers[version]
        if answer.commit is None:
            problems.append(_problem(finding, answer.problem))
            continue
        fixed.append(finding)
        commits[place.value] = answer.commit
        new = pinned(place.value, answer.commit)
        edits.append(Edit(place.start, place.end, new))
        line = text.count("\n", 0, place.start) + 1
        changes[place.start] = Change(line, place.value, new)
        behind = place.after_quote
        if comment_fits(text, behind) and not has_version_comment(text, behind, place.value):
            edits.append(Edit(behind, behind, version_comment(place.value)))

    if not fixed:
        return Repair(text, 0, tuple(problems))
    after = apply(text, edits)
    if reasons := check(text, after, fixed, commits):
        raise RepairRefused(reasons)
    in_order = tuple(changes[start] for start in sorted(changes))
    return Repair(after, len(fixed), tuple(problems), in_order)


def _problem(finding: Finding, reason: str) -> str:
    where = f"job {finding.job_id}"
    if finding.step_index is not None:
        where += f", step {finding.step_index}"
    return f"{where}: {finding.message}. {reason}"
