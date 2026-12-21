"""A plain-text overview of a parsed workflow: triggers, permissions, jobs and steps."""

from workflow_fixer.models import Permissions, Workflow
from workflow_fixer.report.visible_text import visible

MAX_LABEL = 70


def describe_workflow(workflow: Workflow) -> str:
    """A plain-text overview of a workflow: triggers, permissions, jobs and their steps."""
    title = f"{workflow.path}" + (f"  ({workflow.name})" if workflow.name else "")
    lines = [
        title,
        f"  Triggers: {', '.join(workflow.trigger_events())}",
        f"  Permissions: {format_permissions(workflow.permissions)}",
    ]
    for job in workflow.jobs:
        details = [f"runs-on: {job.runs_on}"] if job.runs_on else []
        if job.needs:
            details.append(f"needs: {', '.join(job.needs)}")
        if job.permissions is not None:
            details.append(f"permissions: {format_permissions(job.permissions)}")
        suffix = f"  [{'; '.join(details)}]" if details else ""
        lines.append(f"  Job {job.id}{suffix}")
        if job.uses:
            lines.append(f"    calls reusable workflow {job.uses}")
        for step in job.steps:
            lines.append(f"    {step.index}. {_shorten(step.label)}")
    return "\n".join(visible(line) for line in lines)


def format_permissions(permissions: Permissions) -> str:
    if permissions is None:
        return "not set (repository default applies)"
    if isinstance(permissions, str):
        return permissions
    if not permissions:
        return "none"
    return ", ".join(f"{scope}: {level}" for scope, level in permissions.items())


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_LABEL else text[: MAX_LABEL - 3] + "..."
