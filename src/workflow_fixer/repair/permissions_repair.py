"""Excessive permissions: what the AI is asked, and how its answer gets into the file.

The AI names permissions, nothing else. `permissions_check.py` decides.
"""

from collections.abc import Sequence
from typing import Any

from workflow_fixer.locate import PermissionsPlace, newline_of, permissions_place
from workflow_fixer.models import Finding, Job
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.repair.ai_repair import (
    Kind,
    Skipped,
    Suggestion,
    Task,
    Wrong,
    fingerprint,
    line_of,
    read_json,
)
from workflow_fixer.repair.edit import Edit
from workflow_fixer.repair.permissions_question import MAX_SCRIPTS, MAX_STEPS, question
from workflow_fixer.repair.token_permissions import covered_jobs, permission_reasons, writes
from workflow_fixer.rules.excessive_permissions import RULE_ID, WRITE_ALL

_SHAPE = '{"permissions": {"contents": "read"}}'


def _mark(text: str, data: Any, finding: Finding) -> str:
    """The place and what stood there. So a no stays a no until somebody sets permissions there."""
    where = ("the whole file", "") if finding.job_id is None else ("job", finding.job_id)
    exists = permissions_place(text, finding.job_id).exists
    return fingerprint("permissions", *where, WRITE_ALL if exists else "nothing")


def _task(text: str, data: Any, finding: Finding) -> Task:
    place = permissions_place(text, finding.job_id)
    workflow = parse_workflow_text(text)
    jobs = covered_jobs(workflow, finding)
    _refuse_unclear(jobs)

    def read(answer: str) -> Suggestion:
        parsed = read_json(answer, _SHAPE)
        permissions = parsed.get("permissions")
        if set(parsed) != {"permissions"} or not isinstance(permissions, dict):
            raise Wrong(f"the answer isn't JSON of the shape {_SHAPE}")
        if reasons := permission_reasons(permissions, jobs):
            # Before anything is written into the file: only words that GitHub knows get there.
            raise Wrong("; ".join(reasons))
        if not place.exists and (wanted := writes(permissions)):
            # Asking again would only push the AI towards a list that breaks the job.
            raise Skipped(
                f"It seems to need {', '.join(f'{name}: write' for name in wanted)}. Nothing is "
                "set today, and the repository's default may be read-only, so this could give more "
                "than before. Please set the permissions by hand"
            )
        return Suggestion(
            (Edit(place.start, place.end, _written(text, place, permissions)),),
            line_of(text, place.key_start),
            tuple(permissions.items()),
            (f"permissions: {WRITE_ALL} {place.comment}".rstrip(),) if place.exists else (),
        )

    return Task(lambda earlier: question(jobs, workflow.env, not place.exists, earlier), read)


EXCESSIVE_PERMISSIONS = Kind(RULE_ID, _mark, _task)


def _refuse_unclear(jobs: Sequence[Job]) -> None:
    """Jobs whose file doesn't say what they do aren't for the AI."""
    for job in jobs:
        if job.uses is not None:
            raise Skipped(
                f"Job {job.id} calls another workflow, and what that one needs isn't written here"
            )
        for step in job.steps:
            if (step.uses or "").startswith("./"):
                raise Skipped(
                    f"Job {job.id}, step {step.index} uses an action of this project, and what "
                    "that one needs isn't written here"
                )
    steps = [step for job in jobs for step in job.steps]
    if len(steps) > MAX_STEPS or sum(len(step.run or "") for step in steps) > MAX_SCRIPTS:
        raise Skipped(f"There are more than {MAX_STEPS} steps or {MAX_SCRIPTS} characters to read")


def _written(text: str, place: PermissionsPlace, permissions: dict[str, str]) -> str:
    newline = newline_of(text)
    lines = [f"{newline}{place.indent}{name}: {level}" for name, level in permissions.items()]
    written = "".join(lines) or " {}"
    return written if place.exists else f"permissions:{written}{newline}{newline}"
