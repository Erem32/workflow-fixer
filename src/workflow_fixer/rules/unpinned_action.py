"""Rule: code from other repositories must be pinned to a full commit SHA.

A tag such as `v4` or a branch such as `main` can be moved to different code at
any time, by the action's author or by anyone who takes over their account. A
full commit SHA names one exact version and cannot be moved.
"""

from workflow_fixer.models import Finding, Severity, Workflow

RULE_ID = "unpinned-action"
FULL_SHA_LENGTH = 40
# Lowercase only: GitHub writes commit SHAs in lowercase. An uppercase value is
# read as a tag or branch name, which its owner can move.
SHA_DIGITS = frozenset("0123456789abcdef")


def check_unpinned_actions(workflow: Workflow) -> list[Finding]:
    """Return one finding for every `uses:` that is not pinned to a full commit SHA."""
    findings: list[Finding] = []
    for job in workflow.jobs:
        # A job can call a whole reusable workflow from another repository.
        if job.uses and _is_unpinned(job.uses):
            findings.append(_finding(job.uses, job.id, step_index=None))
        for step in job.steps:
            if step.uses and _is_unpinned(step.uses):
                findings.append(_finding(step.uses, job.id, step.index))
    return findings


def _is_unpinned(uses: str) -> bool:
    if uses.startswith("./"):
        # Code inside this repository changes only together with the workflow itself.
        return False
    if uses.startswith("docker://"):
        # Docker images are pinned differently (by digest); not covered by this rule yet.
        return False
    _, at_sign, ref = uses.rpartition("@")
    if not at_sign:
        return True  # no version at all: GitHub rejects it, and nothing pins it
    return not _is_full_sha(ref)


def _is_full_sha(ref: str) -> bool:
    # A short SHA such as `3d3c42e` is not enough: it can match more than one commit.
    return len(ref) == FULL_SHA_LENGTH and all(char in SHA_DIGITS for char in ref)


def _finding(uses: str, job_id: str, step_index: int | None) -> Finding:
    return Finding(
        rule_id=RULE_ID,
        severity=Severity.MEDIUM,
        message=f"{uses} is not pinned to a full commit SHA",
        job_id=job_id,
        step_index=step_index,
    )
