import pytest

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_dangerous_pull_request_target

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"
OWN_CODE = f"      - uses: actions/checkout@{SHA}\n"
HEAD_SHA = "ref: ${{ github.event.pull_request.head.sha }}"
RUN_HEAD_SHA = "ref: ${{ github.event.workflow_run.head_sha }}"
FORK = "repository: ${{ github.event.pull_request.head.repo.full_name }}"


def _checkout(*inputs: str, action: str = "actions/checkout") -> str:
    """One step with these `with:` lines."""
    lines = "".join(f"          {line}\n" for line in inputs)
    return f"      - uses: {action}@{SHA}\n        with:\n{lines}"


def _check(steps: str, trigger: str = "pull_request_target") -> list[Finding]:
    text = f"on: {trigger}\njobs:\n  test:\n    steps:\n{steps}"
    return check_dangerous_pull_request_target(parse_workflow_text(text))


def test_a_checkout_of_the_pull_requests_code_is_flagged() -> None:
    assert _check(OWN_CODE + _checkout(HEAD_SHA) + "      - run: pytest\n") == [
        Finding(
            rule_id="dangerous-pull-request-target",
            severity=Severity.HIGH,
            message="checks out the pull request's code (github.event.pull_request.head.sha) "
            "under pull_request_target, so an outsider's code can run with this repository's "
            "token and secrets; run it under pull_request instead",
            job_id="test",
            step_index=2,
        )
    ]


@pytest.mark.parametrize(
    "trigger", ["[push, pull_request_target]", "{pull_request_target: {types: [opened]}}"]
)
def test_the_trigger_may_be_written_as_a_list_or_mapping(trigger: str) -> None:
    assert len(_check(_checkout(HEAD_SHA), trigger)) == 1


@pytest.mark.parametrize(
    "trigger",
    ["workflow_run", "[push, workflow_run]", "{workflow_run: {workflows: [Tests]}}"],
)
def test_workflow_run_is_the_same_danger(trigger: str) -> None:
    [finding] = _check(_checkout(RUN_HEAD_SHA), trigger)

    assert "(github.event.workflow_run.head_sha) under workflow_run, so" in finding.message


def test_a_file_with_both_triggers_gives_one_finding_that_names_both() -> None:
    [finding] = _check(_checkout(HEAD_SHA), "[workflow_run, pull_request_target]")

    assert "under pull_request_target and workflow_run, so" in finding.message


def test_a_workflow_run_workflow_may_use_its_own_code() -> None:
    assert _check(OWN_CODE + "      - run: pytest\n", "workflow_run") == []


def test_the_opt_out_input_makes_no_difference() -> None:
    # Older checkout versions need no opt-out, and a SHA does not say which version it is.
    with_opt_out = _checkout(HEAD_SHA, "allow-unsafe-pr-checkout: true")
    assert _check(with_opt_out) == _check(_checkout(HEAD_SHA))


def test_ref_and_repository_in_one_step_give_one_finding() -> None:
    [finding] = _check(_checkout("ref: ${{ github.head_ref }}", FORK))

    assert "(github.head_ref and github.event.pull_request.head.repo.full_name)" in finding.message


def test_the_fork_as_repository_is_enough() -> None:
    assert len(_check(_checkout(FORK))) == 1


def test_every_bad_checkout_is_reported_at_its_own_number() -> None:
    steps = _checkout(HEAD_SHA) + OWN_CODE + _checkout("ref: refs/pull/7/merge", "path: pr")
    assert [finding.step_index for finding in _check(steps)] == [1, 3]


def test_the_trigger_alone_is_not_flagged() -> None:
    base = _checkout("ref: ${{ github.event.pull_request.base.sha }}")
    assert _check(OWN_CODE + base + "      - run: ./scripts/label.sh\n") == []


def test_the_same_checkout_under_pull_request_is_not_flagged() -> None:
    assert _check(_checkout(HEAD_SHA), "pull_request") == []


def test_github_ignores_capitals_in_an_actions_name() -> None:
    assert len(_check(_checkout(HEAD_SHA, action="Actions/Checkout"))) == 1


def test_only_checkout_is_read() -> None:
    # Another action may use `ref:` for something else, such as a status report.
    assert _check(_checkout(HEAD_SHA, action="example-org/report-status")) == []


def test_a_reusable_workflow_job_has_no_steps_to_check() -> None:
    text = (
        "on: pull_request_target\njobs:\n  call:\n"
        f"    uses: org/shared/.github/workflows/x.yml@{SHA}\n"
    )
    assert check_dangerous_pull_request_target(parse_workflow_text(text)) == []
