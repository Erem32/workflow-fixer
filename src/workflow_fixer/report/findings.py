"""Plain-text list of findings, printed under a workflow's overview."""

import textwrap

from workflow_fixer.models import Finding
from workflow_fixer.report.visible_text import visible

NOTE_PREFIX = "      | "  # on every line, so a note is never mistaken for the finding itself
NOTE_WIDTH = 100


def describe_findings(findings: list[Finding]) -> str:
    """One heading line, then one line per finding (severity, rule, where, why) and its notes."""
    if not findings:
        return "  Findings: none"
    lines = [f"  Findings: {len(findings)}"]
    for finding in findings:
        lines.append(
            f"    {finding.severity.upper():<6}  {finding.rule_id}  "
            f"{_location(finding)}: {finding.message}"
        )
        for note in finding.notes:
            lines += _note_lines(note)
    return "\n".join(visible(line) for line in lines)


def _note_lines(note: str) -> list[str]:
    return textwrap.wrap(
        note,
        width=NOTE_WIDTH,
        initial_indent=NOTE_PREFIX,
        subsequent_indent=NOTE_PREFIX,
        break_on_hyphens=False,  # keep names such as script-injection in one piece
    )


def _location(finding: Finding) -> str:
    if finding.job_id is None:
        return "workflow"
    if finding.step_index is None:
        return f"job {finding.job_id}"
    return f"job {finding.job_id}, step {finding.step_index}"
