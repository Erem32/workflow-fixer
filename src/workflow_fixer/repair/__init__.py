"""Repairs a workflow, and checks every repair with plain code."""

from workflow_fixer.repair.ai_kinds import AI_KINDS
from workflow_fixer.repair.ai_repair import AIRepair, Repaired, repair_with_ai
from workflow_fixer.repair.artifact_check import ARTIFACT_CHECKS
from workflow_fixer.repair.check import CHECKS, check
from workflow_fixer.repair.permissions_check import PERMISSION_CHECKS
from workflow_fixer.repair.pin import Change, Repair, RepairRefused, pin_actions
from workflow_fixer.repair.script_check import SCRIPT_CHECKS
from workflow_fixer.repair.token_permissions import WHAT_WRITE_DOES

__all__ = [
    "AI_KINDS",
    "ARTIFACT_CHECKS",
    "CHECKS",
    "PERMISSION_CHECKS",
    "SCRIPT_CHECKS",
    "WHAT_WRITE_DOES",
    "AIRepair",
    "Change",
    "Repair",
    "RepairRefused",
    "Repaired",
    "check",
    "pin_actions",
    "repair_with_ai",
]
