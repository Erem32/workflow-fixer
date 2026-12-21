import pytest

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_unpinned_actions

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def _check_step(uses: str) -> list[Finding]:
    text = f"on: push\njobs:\n  build:\n    steps:\n      - uses: {uses}\n"
    return check_unpinned_actions(parse_workflow_text(text))


@pytest.mark.parametrize(
    "uses",
    [
        "actions/checkout@v4",  # a tag can be moved
        "actions/checkout@main",  # a branch moves with every commit
        "actions/checkout@3d3c42e",  # a short SHA is not unique enough
        "actions/checkout",  # no version at all
        f"actions/checkout@{SHA}0",  # 41 characters: not a full SHA
        f"actions/checkout@{SHA[:-1]}g",  # 40 characters, but not hexadecimal
        f"actions/checkout@{SHA.upper()}",  # uppercase: a tag or branch name, not a SHA
    ],
)
def test_refs_that_can_move_are_flagged(uses: str) -> None:
    assert _check_step(uses) == [
        Finding(
            rule_id="unpinned-action",
            severity=Severity.MEDIUM,
            message=f"{uses} is not pinned to a full commit SHA",
            job_id="build",
            step_index=1,
        )
    ]


@pytest.mark.parametrize(
    "uses",
    [
        f"actions/checkout@{SHA}",  # a full commit SHA cannot be moved
        "./my-local-action",  # code in this repository
        "docker://alpine:3.20",  # Docker images are not covered by this rule
    ],
)
def test_pinned_local_and_docker_are_not_flagged(uses: str) -> None:
    assert _check_step(uses) == []


def test_reusable_workflow_job_is_checked_too() -> None:
    text = "on: push\njobs:\n  release:\n    uses: org/shared/.github/workflows/release.yml@main\n"

    [finding] = check_unpinned_actions(parse_workflow_text(text))

    assert finding.job_id == "release"
    assert finding.step_index is None  # the whole job is the problem, not one step


def test_a_pinned_reusable_workflow_is_fine() -> None:
    uses = f"org/shared/.github/workflows/release.yml@{SHA}"
    text = f"on: push\njobs:\n  release:\n    uses: {uses}\n"
    assert check_unpinned_actions(parse_workflow_text(text)) == []


def test_records_which_job_and_step() -> None:
    text = f"""
on: push
jobs:
  test:
    steps:
      - run: echo no action here
  build:
    steps:
      - uses: actions/checkout@{SHA}
      - uses: actions/setup-python@v5
"""
    [finding] = check_unpinned_actions(parse_workflow_text(text))

    assert (finding.job_id, finding.step_index) == ("build", 2)
