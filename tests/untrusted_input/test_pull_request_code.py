import pytest

from workflow_fixer.untrusted_input import (
    PULL_REQUEST_CODE_NAMES,
    is_untrusted,
    pull_request_code,
)


@pytest.mark.parametrize("name", PULL_REQUEST_CODE_NAMES)
def test_every_listed_name_selects_the_pull_requests_code(name: str) -> None:
    assert pull_request_code(f"${{{{ {name} }}}}") == [name]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("${{ GitHub.Head_Ref }}", ["GitHub.Head_Ref"]),  # GitHub ignores case
        ("${{ github.head_ref || github.head_ref }}", ["github.head_ref"]),  # named once
        ("refs/pull/${{ github.event.pull_request.number }}/merge", ["refs/pull/"]),
        ("${{ format('refs/pull/{0}/head', github.event.number) }}", ["refs/pull/"]),
        # Bracket names are read as the object they start from: a warning, not a miss.
        ("${{ github.event.pull_request['head']['sha'] }}", ["github.event.pull_request"]),
        (
            "${{ github.event.workflow_run.pull_requests[0].head.sha }}",
            ["github.event.workflow_run.pull_requests.*.head.sha"],
        ),
    ],
)
def test_other_ways_to_write_it(text: str, found: list[str]) -> None:
    assert pull_request_code(text) == found


@pytest.mark.parametrize(
    "text",
    [
        "",
        "main",
        "refs/heads/main",
        "${{ github.sha }}",  # under pull_request_target: the default branch
        "${{ github.event.pull_request.base.sha }}",  # base is the target repository's side
        "${{ github.event.pull_request.number }}",  # a number alone selects no code
        "${{ github.event.workflow_run.id }}",
        "github.head_ref",  # not inside ${{ }}, so it is only text
    ],
)
def test_the_repositorys_own_code(text: str) -> None:
    assert pull_request_code(text) == []


def test_a_sha_selects_code_but_is_harmless_as_text() -> None:
    # Why there are two lists: script-injection must not warn about a SHA.
    assert not is_untrusted("github.event.pull_request.head.sha")
    assert not is_untrusted("github.event.workflow_run.head_sha")
