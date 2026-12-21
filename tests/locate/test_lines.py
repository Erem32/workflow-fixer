from pathlib import Path

import pytest

from workflow_fixer.locate import lines_of
from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import find_workflow_files, parse_workflow_text
from workflow_fixer.pipeline import scan

EXAMPLES = Path(__file__).parents[1] / "examples"

# For each example, how the line begins that a person would point at.
EXPECTED = {
    "dangerous-pull-request-target/pr-code-after-tests": (
        "ref: ${{ github.event.workflow_run.head_sha }}"
    ),
    "dangerous-pull-request-target/tests-with-pr-code": (
        "ref: ${{ github.event.pull_request.head.sha }}"
    ),
    "excessive-permissions/no-permissions": "test:",
    "excessive-permissions/release-job-write-all": "permissions: write-all",
    "script-injection/branch-name-after-tests": 'curl --data "Tests finished for',
    "script-injection/issue-title-in-run": 'title="${{ github.event.issue.title }}"',
    "secret-exposure/json-secret-in-log": "DB_PASSWORD: ${{ fromJSON(",
    "secret-exposure/settings-file-in-artifact": 'echo "api_token = $API_TOKEN" > build',
    "unpinned-action/checkout-by-tag": "- uses: actions/checkout@v4",
    "unpinned-action/reusable-workflow-by-branch": "uses: example-org/shared-workflows",
    "unsafe-artifact-transfer/report-into-workspace": "- uses: actions/download-artifact@",
}


def lines(text: str) -> list[str]:
    """`rule: the lines it points at`, without the spaces around them."""
    findings = scan(parse_workflow_text(text))
    assert findings
    rows = text.split("\n")
    return [
        f"{finding.rule_id}: " + " / ".join(row.strip() for row in rows[first - 1 : last])
        for finding, (first, last) in zip(findings, lines_of(text, findings), strict=True)
    ]


def job(steps: str, on: str = "push") -> str:
    return f"on: {on}\npermissions: {{}}\njobs:\n  a:\n    steps:\n{steps}"


def test_every_example_is_listed() -> None:
    assert set(EXPECTED) == {
        f"{folder.parent.name}/{folder.name}" for folder in EXAMPLES.glob("*/*") if folder.is_dir()
    }


@pytest.mark.parametrize("example", EXPECTED)
def test_the_examples(example: str) -> None:
    texts = [f.read_text(encoding="utf-8") for f in find_workflow_files(EXAMPLES / example / "bad")]
    [line] = [line for text in texts if scan(parse_workflow_text(text)) for line in lines(text)]
    assert line.startswith(f"{example.split('/')[0]}: {EXPECTED[example]}")


TITLE = "${{ github.event.issue.title }}"


@pytest.mark.parametrize(
    ("step", "line"),
    [
        (f"      - run: echo {TITLE}\n", f"- run: echo {TITLE}"),
        (f'      - run: "echo {TITLE}"\n', f'- run: "echo {TITLE}"'),
        (f"      - run: |\n          one\n          two {TITLE}\n", f"two {TITLE}"),
        (f"      - run: >-\n          one\n          two {TITLE}\n", f"two {TITLE}"),
        # The first expression is harmless.
        (
            f"      - run: |\n          a ${{{{ github.sha }}}}\n          b {TITLE}\n",
            f"b {TITLE}",
        ),
        # The same expression in a comment behind `|` isn't in the script.
        (f"      - run: | # {TITLE}\n          two {TITLE}\n", f"two {TITLE}"),
        # One expression over two lines.
        (
            "      - run: |\n          a ${{\n          github.head_ref }} b\n",
            "a ${{ / github.head_ref }} b",
        ),
        # Written so strangely that the search finds nothing: then the start of the script.
        (
            '      - name: x\n        run: "echo \\x24{{ github.head_ref }}"\n',
            'run: "echo \\x24{{ github.head_ref }}"',
        ),
    ],
)
def test_the_line_inside_a_script(step: str, line: str) -> None:
    assert lines(job(step)) == [f"script-injection: {line}"]


def test_windows_line_ends_and_a_byte_order_mark() -> None:
    text = "\ufeff" + job(f"      - name: ż 🚀\n        run: |\n          a\n          b {TITLE}\n")
    assert lines(text.replace("\n", "\r\n")) == [f"script-injection: b {TITLE}"]


def test_rare_characters_that_only_yaml_sees_as_a_new_line() -> None:
    text = job(f'      - name: "a\u2028b\x85c"\n      - run: echo {TITLE}\n')
    assert lines(text) == [f"script-injection: - run: echo {TITLE}"]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("on: push\npermissions: write-all\njobs:\n  a: {runs-on: x}\n", "permissions: write-all"),
        ("on: push\npermissions:\njobs:\n  a: {runs-on: x}\n", "permissions:"),
        ("on: push\njobs:\n  a:\n    permissions: {}\n  b:\n    runs-on: x\n", "b:"),
        (
            "on: push\njobs:\n  a:\n    runs-on: x\n    permissions: write-all\n",
            "permissions: write-all",
        ),
    ],
)
def test_permissions(text: str, line: str) -> None:
    assert lines(text) == [f"excessive-permissions: {line}"]


SECRET = "${{ fromJSON(secrets.DB).password }}"
TOP = "on: push\npermissions: {}\n"


@pytest.mark.parametrize(
    ("text", "line"),
    [
        (f"{TOP}env:\n  A: 1\n  B: {SECRET}\njobs:\n  a: {{}}\n", "B: "),
        (f"{TOP}jobs:\n  a:\n    env:\n      A: 1\n      B: {SECRET}\n", "B: "),
        (job(f"      - name: x\n        run: |\n          one\n          two {SECRET}\n"), "two "),
        (job(f"      - uses: ./x\n        with:\n          a: b\n          c: {SECRET}\n"), "c: "),
    ],
)
def test_a_value_from_a_json_secret(text: str, line: str) -> None:
    assert lines(text) == [f"secret-exposure: {line}{SECRET}"]


def test_two_kinds_of_secret_exposure_in_one_step() -> None:
    steps = (
        "      - run: >\n"
        "          python x\n\n"
        f"          echo {SECRET}\n\n"
        "          echo ${{ secrets.KEY }} > file\n"
        f"      - uses: actions/upload-artifact@{'a' * 40}\n"
    )
    assert lines(job(steps)) == [
        f"secret-exposure: echo {SECRET}",
        "secret-exposure: echo ${{ secrets.KEY }} > file",
    ]


def test_the_strangers_repository() -> None:
    step = (
        f"      - uses: actions/checkout@{'a' * 40}\n"
        "        with:\n"
        "          ref: main\n"
        "          repository: ${{ github.event.pull_request.head.repo.full_name }}\n"
    )
    assert lines(job(step, on="pull_request_target")) == [
        "dangerous-pull-request-target: "
        "repository: ${{ github.event.pull_request.head.repo.full_name }}"
    ]


@pytest.mark.parametrize(
    ("text", "line"),
    [
        # `uses:` is there twice: the step is still clear.
        (job("      - name: x\n        uses: a/b@v1\n        uses: a/c@v1\n"), "- name: x"),
        # Taken over from another step.
        (job("      - &x {uses: a/b@v1}\n      - <<: *x\n        name: y\n"), "- <<: *x"),
        # The job is there twice, so not even the job is clear.
        (f"{TOP}jobs:\n  a: {{}}\n  a:\n    steps: [{{uses: a/b@v1}}]\n", "on: push"),
    ],
)
def test_an_unclear_place_gives_the_start_of_the_part_that_is_clear(text: str, line: str) -> None:
    assert lines(text)[-1] == f"unpinned-action: {line}"


def test_a_job_whose_name_is_a_number() -> None:
    assert lines("on: push\njobs:\n  1:\n    runs-on: x\n") == ["excessive-permissions: 1:"]


def test_a_finding_that_fits_nowhere_still_gets_a_line() -> None:
    finding = Finding("new-rule", Severity.LOW, "x", job_id="nobody", step_index=7)
    assert lines_of(job("      - run: x\n"), [finding]) == [(1, 1)]


def test_many_problems_in_a_big_file_are_found_quickly() -> None:
    """Reading the file again for each of the 400 problems would take minutes."""
    text = job("      - uses: a/b@v1\n" * 3_000)
    findings = scan(parse_workflow_text(text))[-400:]
    assert [first for first, _ in lines_of(text, findings)] == list(range(2_606, 3_006))
