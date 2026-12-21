"""The security rules: each one reads a parsed workflow without running it."""

from workflow_fixer.rules.analyser import RULES, run
from workflow_fixer.rules.dangerous_pull_request_target import check_dangerous_pull_request_target
from workflow_fixer.rules.excessive_permissions import check_excessive_permissions
from workflow_fixer.rules.script_injection import check_script_injection
from workflow_fixer.rules.secret_exposure import check_secret_exposure
from workflow_fixer.rules.unpinned_action import check_unpinned_actions
from workflow_fixer.rules.unsafe_artifact_transfer import check_unsafe_artifact_transfer

__all__ = [
    "RULES",
    "check_dangerous_pull_request_target",
    "check_excessive_permissions",
    "check_script_injection",
    "check_secret_exposure",
    "check_unpinned_actions",
    "check_unsafe_artifact_transfer",
    "run",
]
