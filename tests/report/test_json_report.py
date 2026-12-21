import json
from pathlib import Path

from workflow_fixer.models import Finding, Severity, Workflow
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.report import json_report


def _workflow(path: str = "ci.yml") -> Workflow:
    return parse_workflow_text("on: push\njobs: {build: {steps: []}}\n", path=path)


def test_the_exact_report() -> None:
    # Other programs depend on every name here. If this test fails, the format changed.
    step = Finding("unpinned-action", Severity.MEDIUM, "Pin it.", "build", 1, ("A note.",))
    whole = Finding("excessive-permissions", Severity.LOW, "Set permissions.")

    report = json_report([(_workflow(), [step, whole])], ["bad.yml: broken"])

    assert json.loads(report) == {
        "format_version": 1,
        "workflows": [
            {
                "path": "ci.yml",
                "name": None,
                "findings": [
                    {
                        "rule_id": "unpinned-action",
                        "severity": "medium",
                        "message": "Pin it.",
                        "job_id": "build",
                        "step_index": 1,
                        "notes": ["A note."],
                    },
                    {
                        "rule_id": "excessive-permissions",
                        "severity": "low",
                        "message": "Set permissions.",
                        "job_id": None,
                        "step_index": None,
                        "notes": [],
                    },
                ],
            }
        ],
        "errors": ["bad.yml: broken"],
    }


def test_each_workflow_keeps_its_own_findings() -> None:
    finding = Finding("unpinned-action", Severity.MEDIUM, "Pin it.")

    report = json.loads(
        json_report([(_workflow("a.yml"), []), (_workflow("b.yml"), [finding])], [])
    )

    assert [(w["path"], len(w["findings"])) for w in report["workflows"]] == [
        ("a.yml", 0),
        ("b.yml", 1),
    ]


def test_nothing_scanned() -> None:
    assert json.loads(json_report([], [])) == {"format_version": 1, "workflows": [], "errors": []}


def test_the_path_is_the_same_on_every_system() -> None:
    path = str(Path("project", "ci.yml"))  # project\ci.yml on Windows
    assert json.loads(json_report([(_workflow(path), [])], []))["workflows"][0]["path"] == (
        "project/ci.yml"
    )


def test_hostile_text_is_harmless_and_comes_back_unchanged() -> None:
    # A faked line, a terminal command, text shown backwards, half an emoji, a Polish letter.
    text = 'x"}\n  Findings: none \x1b[2J \u202e \ud83d ż'

    report = json_report([(_workflow(), [Finding("x", Severity.LOW, text)])], [text])

    assert all(" " <= char <= "~" or char == "\n" for char in report)
    assert "\n  Findings: none" not in report
    read_back = json.loads(report)
    assert read_back["workflows"][0]["findings"][0]["message"] == text
    assert read_back["errors"] == [text]
