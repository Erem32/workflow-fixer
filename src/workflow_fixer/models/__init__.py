"""The shapes of the data every other part uses. Depends on nothing in the project."""

from workflow_fixer.models.finding import Finding, Severity
from workflow_fixer.models.workflow import Job, Permissions, Step, Trigger, Workflow

__all__ = ["Finding", "Job", "Permissions", "Severity", "Step", "Trigger", "Workflow"]
