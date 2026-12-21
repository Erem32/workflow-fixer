"""Runs every rule on a workflow and joins their findings.

To add a rule, write its file in this folder and add its check function to
RULES. Nothing outside this folder needs to change.
"""

from collections.abc import Callable

from workflow_fixer.models import Finding, Workflow
from workflow_fixer.rules.dangerous_pull_request_target import check_dangerous_pull_request_target
from workflow_fixer.rules.excessive_permissions import check_excessive_permissions
from workflow_fixer.rules.script_injection import check_script_injection
from workflow_fixer.rules.secret_exposure import check_secret_exposure
from workflow_fixer.rules.unpinned_action import check_unpinned_actions
from workflow_fixer.rules.unsafe_artifact_transfer import check_unsafe_artifact_transfer

# A rule reads a workflow and returns what it found.
Rule = Callable[[Workflow], list[Finding]]

RULES: tuple[Rule, ...] = (
    check_unpinned_actions,
    check_excessive_permissions,
    check_script_injection,
    check_dangerous_pull_request_target,
    check_secret_exposure,
    check_unsafe_artifact_transfer,
)


def run(workflow: Workflow) -> list[Finding]:
    """Return the findings of every rule, in the order of RULES."""
    return [finding for rule in RULES for finding in rule(workflow)]
