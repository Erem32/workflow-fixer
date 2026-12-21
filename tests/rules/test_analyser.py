from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import run

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"

CLEAN = f"""
on: push
permissions:
  contents: read
jobs:
  build:
    steps:
      - uses: actions/checkout@{SHA}
"""

# Breaks both rules: an unpinned action, and no permissions anywhere.
TWO_PROBLEMS = """
on: push
jobs:
  build:
    steps:
      - uses: actions/checkout@v4
"""


def test_clean_workflow_has_no_findings() -> None:
    assert run(parse_workflow_text(CLEAN)) == []


def test_the_findings_of_all_rules_are_joined_in_order() -> None:
    findings = run(parse_workflow_text(TWO_PROBLEMS))

    assert [finding.rule_id for finding in findings] == [
        "unpinned-action",
        "excessive-permissions",
    ]
