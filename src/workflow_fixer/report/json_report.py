"""The whole scan as JSON, for other programs to read.

Text from a workflow needs no cleaning here: json.dumps writes line breaks, control
characters and everything outside plain ASCII as codes such as \\n or \\u017c. So it cannot
fake a part of the report, and the reader still gets the exact original text back.
"""

import json
from dataclasses import asdict
from pathlib import PurePath

from workflow_fixer.models import Finding, Workflow

# Goes up when a change would break programs that read the report. A new field does not.
FORMAT_VERSION = 1


def json_report(results: list[tuple[Workflow, list[Finding]]], errors: list[str]) -> str:
    """Every scanned workflow with its findings, then what could not be scanned."""
    report = {
        "format_version": FORMAT_VERSION,
        "workflows": [
            {
                "path": PurePath(workflow.path).as_posix(),  # with `/` on every system
                "name": workflow.name,
                "findings": [asdict(finding) for finding in findings],
            }
            for workflow, findings in results
        ],
        "errors": errors,
    }
    return json.dumps(report, indent=2)
