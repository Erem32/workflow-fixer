"""Rule: a `pull_request_target` workflow must not download the pull request's code.

This trigger gives a run the repository's secrets and a token that may write, even when a
stranger opened the pull request. That is safe while the run uses the repository's own
code, which is what checkout downloads by default. Pointing checkout at the pull request
puts the stranger's files there instead, and the next `pytest` or `make` runs them.

`workflow_run` is the same danger: it has the same rights, and the run that started it may
belong to a stranger's pull request. The rule keeps the name of the better-known trigger.
"""

from workflow_fixer.models import Finding, Severity, Step, Workflow
from workflow_fixer.untrusted_input import pull_request_code

RULE_ID = "dangerous-pull-request-target"
TRIGGERS = ("pull_request_target", "workflow_run")
CHECKOUT = "actions/checkout@"


def check_dangerous_pull_request_target(workflow: Workflow) -> list[Finding]:
    """Return one finding for every checkout of the pull request's code under these triggers."""
    events = workflow.trigger_events()
    triggers = [trigger for trigger in TRIGGERS if trigger in events]
    if not triggers:
        return []
    findings: list[Finding] = []
    for job in workflow.jobs:
        for step in job.steps:
            selectors = _pull_request_selectors(step)
            if selectors:
                findings.append(_finding(selectors, triggers, job.id, step.index))
    return findings


def _pull_request_selectors(step: Step) -> list[str]:
    # Newer checkout versions refuse a fork's code unless `allow-unsafe-pr-checkout` is set.
    # We warn either way: a commit SHA does not tell us, offline, which version it is.
    if not (step.uses or "").lower().startswith(CHECKOUT):
        return []
    # `ref:` says which version to download, `repository:` from where. Either can be the fork's.
    inputs = (step.with_.get("ref", ""), step.with_.get("repository", ""))
    return list(dict.fromkeys(name for value in inputs for name in pull_request_code(value)))


def _finding(selectors: list[str], triggers: list[str], job_id: str, step_index: int) -> Finding:
    return Finding(
        rule_id=RULE_ID,
        # High: anyone who can open a pull request can use it.
        severity=Severity.HIGH,
        # "can run": downloading runs nothing yet. We do not guess whether a later step does.
        message=(
            f"checks out the pull request's code ({' and '.join(selectors)}) under "
            f"{' and '.join(triggers)}, so an outsider's code can run with "
            "this repository's token and secrets; run it under pull_request instead"
        ),
        job_id=job_id,
        step_index=step_index,
    )
