import pytest

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.rules import check_secret_exposure

JSON_PART = "${{ fromJSON(secrets.DB).password }}"
TOKEN_ENV = "env: {TOKEN: '${{ secrets.API_TOKEN }}'}"
UPLOAD = "      - uses: actions/upload-artifact@v7\n"


def _check(steps: str, job: str = "", top: str = "") -> list[Finding]:
    text = f"on: push\n{top}\njobs:\n  build:\n    {job}\n    steps:\n{steps}"
    return check_secret_exposure(parse_workflow_text(text))


def _run(script: str, env: str = TOKEN_ENV) -> str:
    """One step that runs `script`, with the API token in $TOKEN unless told otherwise."""
    lines = "".join(f"          {line}\n" for line in script.splitlines())
    return f"      - {env or 'name: no env'}\n        run: |\n{lines}"


def test_a_value_out_of_a_json_secret_is_flagged() -> None:
    assert _check(_run("./migrate", f"env: {{PASSWORD: '{JSON_PART}'}}")) == [
        Finding(
            rule_id="secret-exposure",
            severity=Severity.MEDIUM,
            message="takes a value out of a JSON secret with fromJSON; GitHub hides only the "
            "whole secret in the log, so this value can be read there; store it as its own secret",
            job_id="build",
            step_index=1,
        )
    ]


def test_a_secret_in_a_file_before_an_upload_is_flagged() -> None:
    assert _check(_run("echo $TOKEN > a.ini") + UPLOAD) == [
        Finding(
            rule_id="secret-exposure",
            severity=Severity.MEDIUM,
            message="writes a secret (TOKEN) to a file and step 2 uploads an artifact; if the "
            "file is in it, everyone who can read the repository can download the secret; keep "
            "the secret out of the file",
            job_id="build",
            step_index=1,
        )
    ]


@pytest.mark.parametrize(
    "step",
    [
        _run(f"./migrate {JSON_PART}", env=""),
        f"      - uses: a/b@v1\n        with: {{password: '{JSON_PART}'}}\n",
        _run("./migrate ${{ FromJson( Secrets.DB )['password'] }}", env=""),
    ],
)
def test_a_json_secret_is_found_anywhere_in_a_step(step: str) -> None:
    assert [finding.step_index for finding in _check(step)] == [1]


def test_a_json_secret_for_a_whole_job_or_workflow_is_reported_there() -> None:
    env = f"env: {{PASSWORD: '{JSON_PART}'}}"
    findings = _check(_run("./migrate"), job=env, top=env)
    assert [(finding.job_id, finding.step_index) for finding in findings] == [
        (None, None),
        ("build", None),
    ]


@pytest.mark.parametrize("value", ["${{ fromJSON(vars.DB).host }}", "${{ secrets.DB }}"])
def test_settings_and_whole_secrets_are_fine(value: str) -> None:
    assert _check(_run("./migrate", f"env: {{VALUE: '{value}'}}")) == []


@pytest.mark.parametrize(
    "script",
    [
        'echo "${TOKEN}" >>a.ini',
        "echo ${{ secrets.API_TOKEN }} > a.ini",
        "echo $TOKEN | tee a.ini",
        "cat > a.ini <<EOF\ntoken = $TOKEN\nEOF",
    ],
)
def test_every_way_to_write_the_secret_is_found(script: str) -> None:
    assert len(_check(_run(script) + UPLOAD)) == 1


def test_the_variable_may_come_from_the_job_or_the_workflow() -> None:
    step = _run("echo $TOKEN > a.ini", env="") + UPLOAD
    assert len(_check(step, job=TOKEN_ENV)) == len(_check(step, top=TOKEN_ENV)) == 1


def test_the_steps_own_variable_wins() -> None:
    assert _check(_run("echo $TOKEN > a.ini", "env: {TOKEN: none}") + UPLOAD, job=TOKEN_ENV) == []


@pytest.mark.parametrize(
    "script",
    [
        "echo $TOKEN | docker login --password-stdin",
        "./deploy $TOKEN 2>&1",
        "./deploy $TOKEN > /dev/null",
        'echo "T=$TOKEN" >> "$GITHUB_ENV"',
        "echo ${{ github.sha }} > version.ini",
    ],
)
def test_a_script_that_saves_no_secret_is_fine(script: str) -> None:
    assert _check(_run(script) + UPLOAD) == []


def test_only_a_later_upload_in_the_same_job_counts() -> None:
    write = _run("echo $TOKEN > a.ini")
    assert _check(write) == []
    assert _check(UPLOAD + write) == []
    assert _check(write + "  other:\n    steps:\n" + UPLOAD) == []


def test_a_later_step_that_is_no_upload_does_not_count() -> None:
    assert _check(_run("echo $TOKEN > a.ini") + "      - uses: actions/checkout@v7\n") == []


def test_github_ignores_capitals_in_an_actions_name() -> None:
    upload = UPLOAD.replace("actions/upload-artifact", "Actions/Upload-Artifact")
    assert len(_check(_run("echo $TOKEN > a.ini") + upload)) == 1


def test_two_secrets_in_one_script_give_one_finding_that_names_both() -> None:
    [finding] = _check(_run("echo $TOKEN ${{ secrets.KEY }} > a.ini") + UPLOAD)
    assert "writes a secret (secrets.KEY and TOKEN) to a file" in finding.message
