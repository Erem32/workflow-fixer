"""Judges a permissions repair. It trusts neither the AI that wrote it nor our own code.

It only gets the two texts and the findings that should be gone. The one thing that may change is
what stands behind `permissions:`, or that this word is there at all. It can't know whether the new
permissions are enough: nobody can by reading. The pull request says so.
"""

import copy
import re
from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Any

import yaml

from workflow_fixer.locate import CannotLocate, PermissionsPlace, newline_of, permissions_place
from workflow_fixer.models import Finding, Workflow
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.compare import Allowed, differences, finding_reasons, only_these_places
from workflow_fixer.repair.token_permissions import (
    MAX_WRITES,
    covered_jobs,
    permission_reasons,
    writes,
)
from workflow_fixer.rules.excessive_permissions import RULE_ID

# What an empty list of reasons stands for, in words for the pull request.
PERMISSION_CHECKS = (
    "The new file is still a readable workflow.",
    "The problem is gone, and there is no new one.",
    "Read as data, only `permissions` in the named place has changed.",
    "There are only names and levels that GitHub knows, never `write-all`, and at most "
    f"{MAX_WRITES} permissions to write.",
    "Where nothing was set before, there is no permission to write.",
    "If a job uses `actions/checkout`, it may still read the code.",
    "All other lines, also comments, are the same character by character. Only a comment directly "
    "behind `write-all` goes with it.",
)


def check_permissions(before: str, after: str, findings: Sequence[Finding]) -> list[str]:
    """The reasons against the repair. Empty means good."""
    if not findings or any(f.rule_id != RULE_ID or f.step_index is not None for f in findings):
        return ["there is no check for this kind of repair"]
    if len({finding.job_id for finding in findings}) != len(findings):
        return ["a place is named twice"]
    try:
        workflow = parse_workflow_text(before)
        old = scan(workflow)
        places = [permissions_place(before, finding.job_id) for finding in findings]
    except (WorkflowParseError, CannotLocate) as error:
        return [f"the old file can't be judged: {error}"]
    if Counter(findings) - Counter(old):
        return ["a finding doesn't belong to the old file"]
    try:
        new = scan(parse_workflow_text(after))
    except WorkflowParseError as error:
        return [f"the new file isn't a readable workflow: {error}"]
    newline = newline_of(before)
    allowed = [_allowed(place, newline) for place in places]
    return [
        *finding_reasons(old, new, findings),
        *_data_reasons(workflow, yaml.safe_load(before), yaml.safe_load(after), findings, places),
        *only_these_places(before, after, allowed, "the permissions"),
    ]


def _data_reasons(
    workflow: Workflow,
    old_data: Any,
    new_data: Any,
    findings: Sequence[Finding],
    places: Sequence[PermissionsPlace],
) -> Iterator[str]:
    old_rest, new_rest = copy.deepcopy(old_data), copy.deepcopy(new_data)
    for finding, place in zip(findings, places, strict=True):
        where = f"job {finding.job_id}" if finding.job_id is not None else "the whole file"
        try:
            permissions = _part(new_rest, finding).pop("permissions")
            _part(old_rest, finding).pop("permissions", None)
        except (KeyError, TypeError, AttributeError):
            yield f"{where}: there are no permissions"
            return
        for reason in permission_reasons(permissions, covered_jobs(workflow, finding)):
            yield f"{where}: {reason}"
        if not place.exists and isinstance(permissions, dict) and (new := writes(permissions)):
            # The repository's default may be read-only. Then this would give more than before.
            yield f"{where}: nothing was set before, so it can't get {', '.join(new)}: write"
    for path, _, _ in differences(old_rest, new_rest, ()):
        yield f"something else has changed: {'.'.join(path) or 'the whole file'}"


def _part(data: Any, finding: Finding) -> Any:
    return data if finding.job_id is None else data["jobs"][finding.job_id]


def _allowed(place: PermissionsPlace, newline: str) -> Allowed:
    """`permissions:` with one line per name, or ` {}` for none at all. No comments."""
    end = re.escape(newline)
    lines = rf"(?:[ ]\{{\}}|(?:{end}{place.indent}[a-z-]+: (?:read|write|none))+)"
    pattern = re.compile(lines if place.exists else rf"permissions:{lines}{end}{end}")

    def accept(after: str, at: int) -> int | None:
        match = pattern.match(after, at)
        if match is None:
            return None
        # A name that is there twice: YAML would silently take the last one.
        names = re.findall(r"([a-z-]+): ", match.group())
        return match.end() if len(set(names)) == len(names) else None

    return Allowed(place.start, place.end, accept)
