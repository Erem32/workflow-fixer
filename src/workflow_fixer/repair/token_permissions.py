"""What GitHub knows about the token's permissions, and which jobs a finding covers.

The names and levels come from GitHub's own documentation of `GITHUB_TOKEN`, as of December 2026.
"""

from collections.abc import Sequence
from typing import Any

from workflow_fixer.models import Finding, Job, Workflow
from workflow_fixer.untrusted_input import find_expressions, names_in

READ, WRITE, NONE = "read", "write", "none"
_ANY = frozenset({READ, WRITE, NONE})

# Name -> the levels it has.
LEVELS: dict[str, frozenset[str]] = {
    "actions": _ANY,
    "artifact-metadata": _ANY,
    "attestations": _ANY,
    "checks": _ANY,
    "code-quality": _ANY,
    "contents": _ANY,
    "copilot-requests": frozenset({WRITE, NONE}),
    "deployments": _ANY,
    "discussions": _ANY,
    "id-token": frozenset({WRITE, NONE}),
    "issues": _ANY,
    "packages": _ANY,
    "pages": _ANY,
    "pull-requests": _ANY,
    "security-events": _ANY,
    "statuses": _ANY,
    "vulnerability-alerts": frozenset({READ, NONE}),
}
# In words for the pull request: a job with `write` can...
WHAT_WRITE_DOES = {
    "actions": "cancel, repeat and delete workflow runs",
    "artifact-metadata": "add records about built packages",
    "attestations": "sign statements about where a package comes from",
    "checks": "set the results shown on commits",
    "code-quality": "upload code quality results",
    "contents": "change the code, and create tags and releases",
    "copilot-requests": "use GitHub Copilot in your organization's name",
    "deployments": "create deployments and change their status",
    "discussions": "write, close and delete discussions",
    "id-token": "sign in to other services, such as a cloud, in this workflow's name",
    "issues": "write, close and label issues",
    "packages": "publish packages",
    "pages": "publish the project's website",
    "pull-requests": "comment on pull requests, label and close them",
    "security-events": "add and close code scanning alerts",
    "statuses": "set the status shown on commits",
}
# More than this is nearly `write-all` again, only longer. Somebody should look at it.
MAX_WRITES = 4

CHECKOUT = "actions/checkout@"
_TOKENS = ("github.token", "secrets.github_token")


def covered_jobs(workflow: Workflow, finding: Finding) -> tuple[Job, ...]:
    """The jobs whose permissions change. At the top: all without their own."""
    if finding.job_id is not None:
        return tuple(job for job in workflow.jobs if job.id == finding.job_id)
    return tuple(job for job in workflow.jobs if job.permissions is None)


def permission_reasons(permissions: Any, jobs: Sequence[Job]) -> list[str]:
    """Why no job should get these permissions. Empty means they are possible."""
    if not isinstance(permissions, dict):
        return ["the permissions aren't a list of names and levels"]
    reasons = []
    for name, level in permissions.items():
        if name not in LEVELS:
            reasons.append(f"GitHub knows no permission {name!r}")
        elif not isinstance(level, str) or level not in LEVELS[name]:
            reasons.append(f"GitHub knows no level {level!r} for {name}")
    if len(writes(permissions)) > MAX_WRITES:
        reasons.append(f"more than {MAX_WRITES} permissions to write are nearly write-all")
    if permissions.get("contents", NONE) == NONE and any(_checks_out(job) for job in jobs):
        reasons.append("actions/checkout needs contents: read")
    return reasons


def writes(permissions: dict[Any, Any]) -> list[str]:
    return [str(name) for name, level in permissions.items() if level == WRITE]


def _checks_out(job: Job) -> bool:
    """With a token of its own, checkout doesn't need the job's."""
    return any(
        (step.uses or "").lower().startswith(CHECKOUT) and "token" not in step.with_
        for step in job.steps
    )


def is_the_token(value: str) -> bool:
    """Does this value contain the job's own token?"""
    return any(
        name.lower() in _TOKENS
        for expression in find_expressions(value)
        for name in names_in(expression.text)
    )
