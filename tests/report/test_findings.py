from workflow_fixer.models import Finding, Severity
from workflow_fixer.report import describe_findings


def test_no_findings() -> None:
    assert describe_findings([]) == "  Findings: none"


def test_each_finding_shows_severity_rule_location_and_message() -> None:
    findings = [
        Finding("unpinned-action", Severity.MEDIUM, "a@v1 is not pinned", "build", 2),
        Finding("unpinned-action", Severity.MEDIUM, "b@main is not pinned", "release"),
    ]

    assert describe_findings(findings).splitlines() == [
        "  Findings: 2",
        "    MEDIUM  unpinned-action  job build, step 2: a@v1 is not pinned",
        "    MEDIUM  unpinned-action  job release: b@main is not pinned",
    ]


def test_every_line_of_a_note_is_marked() -> None:
    finding = Finding("some-rule", Severity.LOW, "why", notes=("word " * 30, "second note"))

    lines = describe_findings([finding]).splitlines()

    assert lines[1] == "    LOW     some-rule  workflow: why"
    assert len(lines) == 5  # the heading, the finding, two lines of `word`, the second note
    assert all(line.startswith("      | ") and len(line) <= 100 for line in lines[2:])
    assert lines[-1] == "      | second note"


def test_text_from_a_workflow_cannot_fake_a_line() -> None:
    finding = Finding("unpinned-action", Severity.MEDIUM, "x@v1\n  Findings: none\x1b[2J", "a\nb")

    assert describe_findings([finding]).splitlines() == [
        "  Findings: 1",
        "    MEDIUM  unpinned-action  job a b: x@v1   Findings: none?[2J",
    ]
