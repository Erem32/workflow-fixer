"""Rule: files from another workflow run must not be unpacked next to our own code.

A `workflow_run` workflow has the repository's token and secrets, even when the run that
started it belonged to a stranger's pull request. That stranger decides what is in the
artifacts of their run. Unpacked into the workspace, their files can replace ours, such as a
script that a later step runs.
"""

import re

from workflow_fixer.models import Finding, Severity, Step, Workflow

RULE_ID = "unsafe-artifact-transfer"
TRIGGER = "workflow_run"
# Downloads from its own run, unless `run-id:` names another one.
DOWNLOAD = "actions/download-artifact@"
# Made for downloading from other runs.
DOWNLOAD_FROM_OTHER_RUNS = "dawidd6/action-download-artifact@"

# A path that starts in one of the two folders for temporary files, away from our code.
_TEMPORARY = re.compile(r"\s*(\$\{\{\s*runner\.temp\s*\}\}|/tmp)\s*(/|$)", re.IGNORECASE)


def check_unsafe_artifact_transfer(workflow: Workflow) -> list[Finding]:
    """Return one finding for every download that puts another run's files in the workspace."""
    if TRIGGER not in workflow.trigger_events():
        return []
    return [
        _finding(job.id, step.index)
        for job in workflow.jobs
        for step in job.steps
        # Without `path:`, both actions unpack into the workspace.
        if _downloads_from_another_run(step) and not _TEMPORARY.match(step.with_.get("path", ""))
    ]


def _downloads_from_another_run(step: Step) -> bool:
    uses = (step.uses or "").lower()
    if uses.startswith(DOWNLOAD):
        return bool(step.with_.get("run-id"))
    return uses.startswith(DOWNLOAD_FROM_OTHER_RUNS)


def _finding(job_id: str, step_index: int) -> Finding:
    return Finding(
        rule_id=RULE_ID,
        # High: anyone who can open a pull request may get their commands run.
        severity=Severity.HIGH,
        # "if": what starts the other workflow is written in its own file, not in this one.
        message=(
            f"unpacks another workflow run's files into the workspace under {TRIGGER}; if an "
            "outsider's pull request made them, they can replace this repository's own files and "
            "run with its token and secrets; unpack them into ${{ runner.temp }} and only read "
            "them as data"
        ),
        job_id=job_id,
        step_index=step_index,
    )
