"""Every example has a bad version with exactly one problem and a good one with none.

The folders say what to expect: `<problem>/<name>/bad` and `<problem>/<name>/good`.
"""

from pathlib import Path

import pytest

from workflow_fixer.parser import find_workflow_files, parse_workflow_file
from workflow_fixer.pipeline import scan
from workflow_fixer.rules import (
    dangerous_pull_request_target,
    excessive_permissions,
    script_injection,
    secret_exposure,
    unpinned_action,
    unsafe_artifact_transfer,
)

EXAMPLES_DIR = Path(__file__).parent
EXAMPLES = sorted(folder for folder in EXAMPLES_DIR.glob("*/*") if folder.is_dir())
PROBLEMS = {
    dangerous_pull_request_target.RULE_ID,
    excessive_permissions.RULE_ID,
    script_injection.RULE_ID,
    secret_exposure.RULE_ID,
    unpinned_action.RULE_ID,
    unsafe_artifact_transfer.RULE_ID,
}


def _name(example: Path) -> str:
    return f"{example.parent.name}/{example.name}"


def _problems_in(version: Path) -> list[str]:
    files = find_workflow_files(version)
    # A missing folder gives no findings either, which would look like a good version.
    assert files, f"{version} has no workflow files"
    return [finding.rule_id for file in files for finding in scan(parse_workflow_file(file))]


def test_every_kind_of_problem_has_an_example() -> None:
    # Without this, an empty folder would make the tests below pass by running none.
    assert {example.parent.name for example in EXAMPLES} == PROBLEMS


@pytest.mark.parametrize("example", EXAMPLES, ids=_name)
def test_the_bad_version_has_exactly_its_folders_problem(example: Path) -> None:
    assert _problems_in(example / "bad") == [example.parent.name]


@pytest.mark.parametrize("example", EXAMPLES, ids=_name)
def test_the_good_version_has_no_problem(example: Path) -> None:
    assert _problems_in(example / "good") == []
