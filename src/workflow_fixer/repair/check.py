"""Judges a repair. It trusts neither the code nor the AI that wrote it.

It only gets the two texts, the findings that should be gone, and for pinning the commits GitHub
named. A repair is good only if the list of reasons against it is empty. Pinning is judged here,
each kind of AI repair in a file of its own. All other kinds are refused, and a mix too.
"""

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence

import yaml

from workflow_fixer.locate import CannotLocate, Place, place_of_uses
from workflow_fixer.models import Finding
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.artifact_check import check_artifacts
from workflow_fixer.repair.compare import differences, finding_reasons
from workflow_fixer.repair.permissions_check import check_permissions
from workflow_fixer.repair.script_check import check_scripts
from workflow_fixer.repair.uses import comment_fits, pinned, version_comment
from workflow_fixer.rules import (
    excessive_permissions,
    script_injection,
    unsafe_artifact_transfer,
)
from workflow_fixer.rules.unpinned_action import RULE_ID

# What an empty list of reasons stands for, in words for the pull request.
CHECKS = (
    "The new file is still a readable workflow.",
    "The problem is gone, and there is no new one.",
    "Read as data, only the pinned values have changed.",
    "All other lines, also comments, are the same character by character.",
)

_COMMIT = re.compile(r"[0-9a-f]{40}")

# Kind of problem -> the check for its AI repair.
_AI_CHECKS = {
    script_injection.RULE_ID: check_scripts,
    excessive_permissions.RULE_ID: check_permissions,
    unsafe_artifact_transfer.RULE_ID: check_artifacts,
}


def check(
    before: str, after: str, findings: Sequence[Finding], commits: Mapping[str, str] | None = None
) -> list[str]:
    """The reasons against the repair. Empty means good.

    `findings` are the ones this repair should remove. For pinning, `commits` says which commit
    GitHub named for each old value, for example {"actions/checkout@v4": "3d3c42e..."}.
    """
    kinds = {finding.rule_id for finding in findings}
    ai_check = _AI_CHECKS.get(next(iter(kinds))) if len(kinds) == 1 else None
    if commits is None and ai_check:
        return ai_check(before, after, findings)
    if kinds != {RULE_ID} or commits is None:
        return ["there is no check for this kind of repair"]
    try:
        old = scan(parse_workflow_text(before))
        places = [place_of_uses(before, finding) for finding in findings]
    except (WorkflowParseError, CannotLocate) as error:
        return [f"the old file can't be judged: {error}"]
    if Counter(findings) - Counter(old):
        return ["a finding doesn't belong to the old file"]
    for place in places:
        if not _COMMIT.fullmatch(commits.get(place.value, "")):
            return [f"GitHub named no commit for {place.value}"]

    reasons = _text_reasons(before, after, places, commits)
    try:
        new = scan(parse_workflow_text(after))
    except WorkflowParseError as error:
        return [f"the new file isn't a readable workflow: {error}", *reasons]
    return [
        *finding_reasons(old, new, findings),
        *_data_reasons(before, after, findings, commits),
        *reasons,
    ]


def _data_reasons(
    before: str, after: str, findings: Sequence[Finding], commits: Mapping[str, str]
) -> Iterator[str]:
    """Check 3: read as data, only the values of these findings have changed."""
    allowed = {
        ("jobs", finding.job_id, "uses")
        if finding.step_index is None
        else ("jobs", finding.job_id, "steps", str(finding.step_index), "uses")
        for finding in findings
    }
    for path, old, new in differences(yaml.safe_load(before), yaml.safe_load(after), ()):
        if path not in allowed:
            yield f"something else has changed: {'.'.join(path) or 'the whole file'}"
        elif new != pinned(str(old), commits.get(str(old), "")):
            yield f"{'.'.join(path)} isn't the commit that GitHub named"


def _text_reasons(
    before: str, after: str, places: Sequence[Place], commits: Mapping[str, str]
) -> list[str]:
    """Check 4: every other character is the same.

    We walk through both texts. Between two places they must be equal. At a place, only the new
    value may stand there, and behind it the old version as a comment, if a comment fits.
    """
    # All positions in the new text that we can have reached. Mostly there is just one.
    reached = {0}
    done = 0
    unique = sorted(set(places), key=lambda place: place.start)
    for place in unique:
        new_value = pinned(place.value, commits[place.value])
        gap = before[done : place.start] + new_value + before[place.end : place.after_quote]
        reached = {at + len(gap) for at in reached if after.startswith(gap, at)}
        if comment_fits(before, place.after_quote):
            comment = version_comment(place.value)
            reached |= {at + len(comment) for at in reached if after.startswith(comment, at)}
        done = place.after_quote
    rest = before[done:]
    if any(after[at:] == rest for at in reached):
        return []
    return [f"more than the pinned places has changed, {_first_difference(before, after, unique)}"]


def _first_difference(before: str, after: str, places: Sequence[Place]) -> str:
    """Only a hint for the reader: the first changed line where nothing was to be pinned."""
    expected = {before.count("\n", 0, place.start) for place in places}
    old, new = before.split("\n"), after.split("\n")
    if len(old) != len(new):
        return f"it has {len(new)} lines instead of {len(old)}"
    for number, (one, other) in enumerate(zip(old, new, strict=True)):
        if one != other and number not in expected:
            return f"see line {number + 1}"
    return "in a line with a pinned place"
