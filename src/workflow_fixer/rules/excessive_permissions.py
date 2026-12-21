"""Rule: the workflow's token should get only the permissions it needs.

Every run gets a `GITHUB_TOKEN`. Whoever manages to run code in the workflow
can use it, so its permissions decide how much damage they can do. A job uses
its own `permissions:` if it has them; otherwise it inherits the workflow's;
if neither is set, a repository setting we cannot see from the file applies.
"""

from workflow_fixer.models import Finding, Severity, Workflow

RULE_ID = "excessive-permissions"
WRITE_ALL = "write-all"


def check_excessive_permissions(workflow: Workflow) -> list[Finding]:
    """Report `write-all` and missing permissions, at the level where they are fixed."""
    findings: list[Finding] = []

    # Only jobs without their own `permissions:` are affected by the workflow's setting.
    inheriting = [job.id for job in workflow.jobs if job.permissions is None]
    if inheriting and workflow.permissions is None:
        findings.append(
            _finding(
                Severity.LOW,
                f"no permissions set for {_jobs(inheriting)}: the repository default "
                "applies, which may allow writing",
            )
        )
    elif inheriting and workflow.permissions == WRITE_ALL:
        findings.append(
            _finding(
                Severity.MEDIUM,
                f"permissions: write-all gives every write permission to {_jobs(inheriting)}",
            )
        )

    for job in workflow.jobs:
        if job.permissions == WRITE_ALL:
            findings.append(
                _finding(
                    Severity.MEDIUM,
                    "permissions: write-all gives this job every write permission",
                    job.id,
                )
            )
    return findings


def _jobs(job_ids: list[str]) -> str:
    noun = "job" if len(job_ids) == 1 else "jobs"
    return f"{noun} {', '.join(job_ids)}"


def _finding(severity: Severity, message: str, job_id: str | None = None) -> Finding:
    # job_id None means the fix belongs at the top of the workflow file.
    return Finding(rule_id=RULE_ID, severity=severity, message=message, job_id=job_id)
