import pytest

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_excessive_permissions


def _check(
    workflow_permissions: str, test_permissions: str = "", release_permissions: str = ""
) -> list[Finding]:
    """Two jobs, test and release; each argument is a `permissions:` line or nothing."""
    text = f"""
on: push
{workflow_permissions}
jobs:
  test:
    {test_permissions}
    steps:
      - run: pytest
  release:
    {release_permissions}
    steps:
      - run: ./publish.sh
"""
    return check_excessive_permissions(parse_workflow_text(text))


def _finding(severity: Severity, message: str, job_id: str | None = None) -> Finding:
    return Finding("excessive-permissions", severity, message, job_id)


def test_nothing_set_anywhere_is_one_low_finding_for_the_workflow() -> None:
    assert _check("") == [
        _finding(
            Severity.LOW,
            "no permissions set for jobs test, release: the repository default "
            "applies, which may allow writing",
        )
    ]


def test_only_jobs_without_their_own_permissions_are_named() -> None:
    [finding] = _check("", release_permissions="permissions: {contents: write}")

    assert finding.message.startswith("no permissions set for job test:")


def test_nothing_is_missing_when_every_job_sets_its_own_permissions() -> None:
    assert _check("", "permissions: {contents: read}", "permissions: {contents: write}") == []


def test_write_all_on_a_job_is_flagged_on_that_job() -> None:
    findings = _check("permissions: {contents: read}", release_permissions="permissions: write-all")

    assert findings == [
        _finding(
            Severity.MEDIUM,
            "permissions: write-all gives this job every write permission",
            "release",
        )
    ]


def test_write_all_on_the_workflow_names_the_jobs_that_inherit_it() -> None:
    findings = _check("permissions: write-all", test_permissions="permissions: {contents: read}")

    assert findings == [
        _finding(
            Severity.MEDIUM, "permissions: write-all gives every write permission to job release"
        )
    ]


def test_write_all_that_every_job_overrides_is_harmless() -> None:
    findings = _check(
        "permissions: write-all",
        test_permissions="permissions: {contents: read}",
        release_permissions="permissions: {contents: write}",
    )

    assert findings == []


@pytest.mark.parametrize(
    "workflow_permissions",
    [
        "permissions: {contents: read}",  # least privilege
        "permissions: read-all",  # may read everything, but never write
        "permissions: {}",  # no permissions at all
        "permissions: {contents: write}",  # a specific write may be needed, e.g. for a release
    ],
)
def test_safe_or_specific_permissions_are_not_flagged(workflow_permissions: str) -> None:
    assert _check(workflow_permissions) == []
