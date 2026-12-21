"""The kinds of problems that are repaired with the AI's help."""

from workflow_fixer.repair.artifact_repair import UNSAFE_ARTIFACT_TRANSFER
from workflow_fixer.repair.permissions_repair import EXCESSIVE_PERMISSIONS
from workflow_fixer.repair.script_repair import SCRIPT_INJECTION

# In the order in which their jobs are saved. With few AI calls left, the first ones get them: the
# two where a stranger could run commands come before the permissions.
AI_KINDS = {
    kind.rule_id: kind
    for kind in (SCRIPT_INJECTION, UNSAFE_ARTIFACT_TRANSFER, EXCESSIVE_PERMISSIONS)
}
