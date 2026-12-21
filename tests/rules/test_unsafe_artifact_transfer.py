import pytest

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_unsafe_artifact_transfer

RUN_ID = "run-id: ${{ github.event.workflow_run.id }}"
OTHER_ACTION = "dawidd6/action-download-artifact"


def _download(*inputs: str, action: str = "actions/download-artifact") -> str:
    """One step with these `with:` lines."""
    lines = "".join(f"          {line}\n" for line in ("name: report", *inputs))
    return f"      - uses: {action}@v8\n        with:\n{lines}"


def _check(steps: str, trigger: str = "workflow_run") -> list[Finding]:
    text = f"on: {trigger}\njobs:\n  comment:\n    steps:\n{steps}"
    return check_unsafe_artifact_transfer(parse_workflow_text(text))


def test_another_runs_files_in_the_workspace_are_flagged() -> None:
    assert _check("      - uses: actions/checkout@v7\n" + _download(RUN_ID)) == [
        Finding(
            rule_id="unsafe-artifact-transfer",
            severity=Severity.HIGH,
            message="unpacks another workflow run's files into the workspace under workflow_run; "
            "if an outsider's pull request made them, they can replace this repository's own "
            "files and run with its token and secrets; unpack them into ${{ runner.temp }} and "
            "only read them as data",
            job_id="comment",
            step_index=2,
        )
    ]


@pytest.mark.parametrize(
    "trigger", ["[push, workflow_run]", "{workflow_run: {workflows: [Tests], types: [completed]}}"]
)
def test_the_trigger_may_be_written_as_a_list_or_mapping(trigger: str) -> None:
    assert len(_check(_download(RUN_ID), trigger)) == 1


@pytest.mark.parametrize("path", [".", "report", "${{ github.workspace }}/report", "/tmpfiles"])
def test_every_folder_that_is_not_temporary_is_flagged(path: str) -> None:
    assert len(_check(_download(RUN_ID, f"path: {path}"))) == 1


@pytest.mark.parametrize("path", ["${{ runner.temp }}/report", "${{runner.temp}}", "/tmp/report"])
def test_a_temporary_folder_is_fine(path: str) -> None:
    assert _check(_download(RUN_ID, f"path: {path}")) == []


def test_the_action_made_for_other_runs_needs_no_run_id() -> None:
    assert len(_check(_download(action=OTHER_ACTION))) == 1
    assert _check(_download("path: ${{ runner.temp }}", action=OTHER_ACTION)) == []


def test_github_ignores_capitals_in_an_actions_name() -> None:
    assert len(_check(_download(RUN_ID, action="Actions/Download-Artifact"))) == 1


def test_every_bad_download_is_reported() -> None:
    findings = _check(_download(RUN_ID) + _download(RUN_ID, "path: more"))
    assert [finding.step_index for finding in findings] == [1, 2]


@pytest.mark.parametrize(
    "steps",
    [
        _download(),  # no run-id: the files come from this same run
        _download(RUN_ID, action="some/other-action"),
        "      - run: cat report.txt\n",
    ],
)
def test_steps_that_fetch_nothing_from_another_run_are_fine(steps: str) -> None:
    assert _check(steps) == []


def test_another_trigger_is_not_this_rules_problem() -> None:
    assert _check(_download(RUN_ID), trigger="push") == []


def test_a_job_that_calls_a_reusable_workflow_has_nothing_to_check() -> None:
    text = "on: workflow_run\njobs:\n  call:\n    uses: ./.github/workflows/report.yml\n"
    assert check_unsafe_artifact_transfer(parse_workflow_text(text)) == []
