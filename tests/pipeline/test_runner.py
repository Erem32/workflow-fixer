from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan, scan_files

UNPINNED = """
on: push
permissions:
  contents: read
jobs:
  build:
    steps:
      - uses: actions/checkout@v4
"""


def test_scan_runs_the_rules() -> None:
    [finding] = scan(parse_workflow_text(UNPINNED))

    assert finding.rule_id == "unpinned-action"


def test_scan_files_keeps_going_after_a_broken_file() -> None:
    results, errors = scan_files({"bad.yml": "on: [", "good.yml": UNPINNED})

    [(workflow, findings)] = results
    assert workflow.path == "good.yml"
    assert findings == scan(workflow)
    assert len(errors) == 1
    assert errors[0].startswith("bad.yml: ")
