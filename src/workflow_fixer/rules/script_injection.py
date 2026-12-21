"""Rule: a `run:` script must not contain values an outsider can choose.

Before the shell starts, GitHub pastes the value of every `${{ ... }}` into the
script's text. If that value is an issue title or a branch name, whoever chose
it is writing part of the script: their text runs as commands. Passing the value
through `env:` instead keeps the script text fixed, and the shell reads the
variable as data.
"""

from workflow_fixer.models import Finding, Severity, Workflow
from workflow_fixer.untrusted_input import find_expressions

RULE_ID = "script-injection"


def check_script_injection(workflow: Workflow) -> list[Finding]:
    """Return one finding for every step whose `run:` script reads untrusted values."""
    findings: list[Finding] = []
    for job in workflow.jobs:
        for step in job.steps:
            names = _untrusted_names(step.run) if step.run else []
            if names:
                findings.append(_finding(names, job.id, step.index))
    return findings


def _untrusted_names(script: str) -> list[str]:
    # Every untrusted name of every expression, each once, in the order they appear.
    names = [name for expr in find_expressions(script) for name in expr.untrusted_names]
    return list(dict.fromkeys(names))


def _finding(names: list[str], job_id: str, step_index: int) -> Finding:
    # One finding per step, not per expression: the fix (move values into env:) is per step.
    verb = "is" if len(names) == 1 else "are"
    return Finding(
        rule_id=RULE_ID,
        # High: anyone who can open an issue or a pull request can run commands
        # with the job's token and secrets.
        severity=Severity.HIGH,
        message=(
            f"{' and '.join(names)} {verb} pasted into the shell script, so an outsider's "
            "text can run as commands; pass it in through env: instead"
        ),
        job_id=job_id,
        step_index=step_index,
    )
