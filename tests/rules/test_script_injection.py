from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_script_injection

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"


def _check(steps: str, job_extra: str = "") -> list[Finding]:
    """Check one job called `triage`; `steps` is the YAML under `steps:`, indented by 6."""
    text = f"on: issues\njobs:\n  triage:\n{job_extra}    steps:\n{steps}"
    return check_script_injection(parse_workflow_text(text))


def test_an_issue_title_in_a_script_is_flagged() -> None:
    steps = '      - run: echo start\n      - run: echo "${{ github.event.issue.title }}"\n'
    assert _check(steps) == [
        Finding(
            rule_id="script-injection",
            severity=Severity.HIGH,
            message="github.event.issue.title is pasted into the shell script, so an "
            "outsider's text can run as commands; pass it in through env: instead",
            job_id="triage",
            step_index=2,
        )
    ]


def test_a_branch_name_that_arrives_through_workflow_run_is_flagged() -> None:
    steps = '      - run: echo "${{ github.event.workflow_run.head_branch }}"\n'
    [finding] = _check(steps)

    assert finding.message.startswith("github.event.workflow_run.head_branch is pasted")


def test_values_github_chooses_are_not_flagged() -> None:
    steps = '      - run: echo "${{ github.sha }} ${{ github.event.issue.number }}"\n'
    assert _check(steps) == []


def test_untrusted_values_outside_a_script_are_not_flagged() -> None:
    # In env:, with: and if: the value is not pasted into script text.
    job_extra = "    if: ${{ github.event.issue.title != '' }}\n"
    steps = (
        "      - env:\n"
        "          TITLE: ${{ github.event.issue.title }}\n"
        '        run: echo "$TITLE"\n'
        f"      - uses: actions/github-script@{SHA}\n"
        "        with:\n"
        "          title: ${{ github.event.issue.title }}\n"
    )
    assert _check(steps, job_extra) == []


def test_two_untrusted_values_in_one_step_give_one_finding() -> None:
    steps = (
        "      - run: |\n"
        '          echo "${{ github.head_ref }}"\n'
        '          echo "${{ github.event.issue.title }}"\n'
        '          echo "${{ github.head_ref }}"\n'
    )
    [finding] = _check(steps)

    # Each value is named once, in the order it first appears.
    assert finding.message.startswith(
        "github.head_ref and github.event.issue.title are pasted into the shell script"
    )


def test_every_bad_step_is_reported_at_its_own_number() -> None:
    steps = (
        '      - run: echo "${{ github.event.issue.body }}"\n'
        "      - run: echo fine\n"
        '      - run: echo "${{ github.event.comment.body }}"\n'
    )
    assert [finding.step_index for finding in _check(steps)] == [1, 3]


def test_a_reusable_workflow_job_has_no_scripts_to_check() -> None:
    text = f"on: issues\njobs:\n  call:\n    uses: org/shared/.github/workflows/x.yml@{SHA}\n"

    assert check_script_injection(parse_workflow_text(text)) == []
