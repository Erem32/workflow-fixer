import pytest

from workflow_fixer.repair.ai_question import Earlier, secret_in
from workflow_fixer.repair.script_question import SCHEMA, SYSTEM, Step, question

STEP = Step(
    problem="github.event.issue.title is pasted into the shell script",
    script='echo "${{ github.event.issue.title }}"\n',
    untrusted=("${{ github.event.issue.title }}",),
    names_in_use=("GH_TOKEN",),
)


def test_the_question_has_the_step_and_nothing_else() -> None:
    request = question(STEP)

    assert request.system == SYSTEM
    assert request.json_schema == SCHEMA
    assert STEP.script in request.prompt
    assert "GH_TOKEN" in request.prompt
    assert "refused" not in request.prompt


def test_the_fence_belongs_to_this_script() -> None:
    one, other = question(STEP), question(Step("p", "echo 2\n", (), ()))
    tag = one.prompt.split("BEGIN-")[1][:12]
    assert f"\nEND-{tag}" in one.prompt
    assert tag not in other.prompt


def test_earlier_answers_and_their_reasons_are_in_the_next_question() -> None:
    request = question(STEP, [Earlier('{"env": []}', ("no new variable",))])

    assert "Your answer number 1 was refused" in request.prompt
    assert '{"env": []}' in request.prompt and "- no new variable" in request.prompt


def test_the_same_question_is_the_same_text() -> None:
    assert question(STEP) == question(STEP)  # so a saved answer is found again


@pytest.mark.parametrize(
    "text",
    [
        "ghp_" + "a" * 36,
        "ghs_" + "b" * 36,
        "github_pat_" + "c" * 30,
        "AIza" + "d" * 35,
        "-----BEGIN RSA PRIVATE KEY-----",
        "xoxb-1234567890-abc",
        "sk-" + "e" * 30,
        "AKIA" + "F" * 16,
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NSJ9.x",
        "postgresql+psycopg://worker:secret@db/fixer",
        "https://user:pass@example.com",
    ],
)
def test_text_like_a_secret_is_found(text: str) -> None:
    assert secret_in(f"curl -H 'x: {text}'")


@pytest.mark.parametrize(
    "text",
    ['echo "$TITLE"', "${{ secrets.TOKEN }}", "https://example.com/a:b", "ghp_short", "risk-free"],
)
def test_normal_text_is_not_a_secret(text: str) -> None:
    assert not secret_in(text)
