"""The functions that check workflows, for every entry point to call."""

from collections.abc import Mapping

from workflow_fixer import rules
from workflow_fixer.models import Finding, Workflow
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text


def scan(workflow: Workflow) -> list[Finding]:
    """Run every rule on the workflow and return the findings."""
    return rules.run(workflow)


def scan_files(files: Mapping[str, str]) -> tuple[list[tuple[Workflow, list[Finding]]], list[str]]:
    """Check files that are already in memory, given as path -> text.

    Returns the checked workflows with their findings, then what could not be read. One broken
    file doesn't hide the others.
    """
    results: list[tuple[Workflow, list[Finding]]] = []
    errors: list[str] = []
    for path, text in files.items():
        try:
            workflow = parse_workflow_text(text, path)
        except WorkflowParseError as error:
            errors.append(str(error))
            continue
        results.append((workflow, scan(workflow)))
    return results, errors
