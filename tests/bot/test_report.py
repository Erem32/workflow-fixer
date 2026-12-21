import httpx2
import pytest
from private_github import APP_ID, PASS, PrivateGitHub

from workflow_fixer.bot.report import Check, make_check, show_check
from workflow_fixer.github_files import AccessRefused, GitHubUnreachable, RequestLimitReached
from workflow_fixer.pipeline import scan_files

COMMIT = "1234567890abcdef1234567890abcdef12345678"
GOOD = "on: push\npermissions: {}\njobs: {a: {runs-on: x}}\n"
BAD = """\
on: issues
jobs:
  a:
    runs-on: x
    steps:
      - uses: octo/action@v1
      - run: |
          echo hello
          echo "${{ github.event.issue.title }}"
"""


def _check(files: dict[str, str]) -> Check:
    return make_check(files, *scan_files(files))


def _many(problems: int) -> Check:
    steps = "".join(f"      - uses: octo/action@v{number}\n" for number in range(problems))
    return _check(
        {"ci.yml": f"on: push\npermissions: {{}}\njobs:\n  a:\n    steps:\n{steps}      - run: x\n"}
    )


def _show(check: Check) -> None:
    show_check("octo/app", COMMIT, check, app_id=APP_ID, access=PASS)


# What the check says


def test_every_problem_gets_a_note_at_its_line_the_worst_first() -> None:
    check = _check({"a.yml": GOOD, "b.yml": BAD})
    assert (check.conclusion, check.title) == ("failure", "3 problems")
    places = [
        (
            note["path"],
            note["start_line"],
            note["end_line"],
            note["annotation_level"],
            note["title"],
        )
        for note in check.notes
    ]
    assert places == [
        ("b.yml", 9, 9, "failure", "script-injection (high)"),
        ("b.yml", 6, 6, "warning", "unpinned-action (medium)"),
        ("b.yml", 3, 3, "notice", "excessive-permissions (low)"),
    ]
    assert check.notes[1]["message"] == "octo/action@v1 is not pinned to a full commit SHA"
    assert "2 workflow files checked" in check.summary
    assert "| `script-injection` | 1 |" in check.summary


def test_the_notes_of_several_files_keep_their_own_lines() -> None:
    check = _check({"a.yml": BAD, "b.yml": "# one line more\n" + BAD})
    assert [(note["path"], note["start_line"]) for note in check.notes] == [
        ("a.yml", 9),
        ("b.yml", 10),
        ("a.yml", 6),
        ("b.yml", 7),
        ("a.yml", 3),
        ("b.yml", 4),
    ]


def test_no_problems_is_green_but_no_proof() -> None:
    check = _check({"a.yml": GOOD})
    assert (check.conclusion, check.title, check.notes) == ("success", "No problems found", [])
    assert "doesn't prove" in check.summary


@pytest.mark.parametrize(
    ("files", "errors", "conclusion", "title"),
    [
        ({}, ["there are no workflow files"], "neutral", "Nothing was checked"),
        ({"x.yml": "on: ["}, [], "neutral", "Nothing was checked"),
        (
            {"x.yml": "on: [", "a.yml": GOOD},
            [],
            "neutral",
            "No problems found, but 1 file can't be read",
        ),
        ({"x.yml": "on: [", "b.yml": BAD}, [], "failure", "3 problems, but 1 file can't be read"),
    ],
)
def test_an_incomplete_check_is_never_green(
    files: dict[str, str], errors: list[str], conclusion: str, title: str
) -> None:
    results, broken = scan_files(files)
    check = make_check(files, results, broken + errors)
    assert (check.conclusion, check.title) == (conclusion, title)
    assert f"\n    {(broken + errors)[0][:10]}" in check.summary


def test_text_from_a_workflow_cannot_become_part_of_the_page() -> None:
    nasty = "@somebody ![x](https://evil.example) </code> ```\n\n# Fake: no problems"
    files = {"ci.yml": "on: push\njobs:\n  '@somebody':\n    steps: [{uses: '![x](evil) @v1'}]\n"}
    results, _ = scan_files(files)
    check = make_check(files, results, [f"x.yml: {nasty}\x1b[2J", *["y"] * 30])
    assert check.conclusion == "failure"
    suspicious = [
        line
        for line in check.summary.split("\n")
        if any(word in line for word in ("somebody", "evil", "Fake", "```"))
    ]
    assert len(suspicious) == 1
    assert suspicious[0].startswith("    ")  # code: GitHub shows it exactly as it is
    assert "\x1b" not in check.summary
    assert "    ... and 11 more" in check.summary


def test_the_summary_is_never_longer_than_github_allows() -> None:
    check = make_check({}, [], ["x" * 100_000] * 100)
    assert len(check.summary) < 65_535


def test_a_long_message_is_cut() -> None:
    check = _check({"ci.yml": BAD.replace("octo/action@v1", "octo/" + "a" * 100_000 + "@v1")})
    [message] = [note["message"] for note in check.notes if "unpinned" in note["title"]]
    assert len(message) == 2_000
    assert message.endswith("...")


def test_too_many_problems_are_counted_and_said() -> None:
    check = _many(502)
    assert check.title == "502 problems"
    assert len(check.notes) == 500
    assert "**2 more problems aren't shown" in check.summary
    assert "aren't shown" not in _many(500).summary


# How it gets to GitHub


@pytest.mark.parametrize(
    ("problems", "requests"), [(0, 1), (1, 1), (50, 1), (51, 2), (100, 2), (120, 3)]
)
def test_at_most_50_notes_per_request(github: PrivateGitHub, problems: int, requests: int) -> None:
    check = _many(problems)
    _show(check)
    [shown] = github.checks
    assert shown["notes"] == check.notes
    assert len(shown["notes"]) == problems
    assert (shown["name"], shown["head_sha"]) == ("workflow-fixer", COMMIT)
    assert shown["status"] == "completed"
    assert shown["conclusion"] == ("failure" if problems else "success")
    methods = [method for method, _ in github.requests]
    assert methods == ["GET", "POST", *["PATCH"] * (requests - 1)]


def test_the_second_time_nothing_is_added(github: PrivateGitHub) -> None:
    _show(_many(60))
    before = len(github.requests)
    _show(_many(60))
    assert len(github.checks) == 1
    assert len(github.checks[0]["notes"]) == 60
    assert github.requests[before:] == [("GET", f"/repos/octo/app/commits/{COMMIT}/check-runs")]


@pytest.mark.parametrize("stop_before", [2, 3])
def test_a_half_finished_check_is_continued(github: PrivateGitHub, stop_before: int) -> None:
    """The worker dies before the second or the third request with notes."""
    check = _many(120)

    def die(method: str, path: str) -> httpx2.Response | None:
        writes = [entry for entry in github.requests if entry[0] != "GET"]
        return httpx2.Response(500) if len(writes) == stop_before else None

    github.interrupt = die
    with pytest.raises(GitHubUnreachable):
        _show(check)
    [half] = github.checks
    assert half["status"] == "in_progress"  # no mark yet
    assert len(half["notes"]) == 50 * (stop_before - 1)

    github.interrupt = lambda method, path: None
    _show(check)
    assert len(github.checks) == 1
    assert half["notes"] == check.notes
    assert (half["status"], half["conclusion"]) == ("completed", "failure")


def test_only_the_mark_was_missing(github: PrivateGitHub) -> None:
    check = _many(50)
    _show(check)
    github.checks[0] |= {"status": "in_progress", "conclusion": None}
    _show(check)
    assert len(github.checks[0]["notes"]) == 50
    assert github.checks[0]["conclusion"] == "failure"


def test_another_apps_check_with_the_same_name_is_not_ours(github: PrivateGitHub) -> None:
    _show(_many(1))
    github.checks[0]["app"] = "999"
    _show(_many(1))
    assert [check["app"] for check in github.checks] == ["999", APP_ID]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx2.Response(403), AccessRefused),
        (httpx2.Response(401), AccessRefused),
        (httpx2.Response(422), AccessRefused),
        (httpx2.Response(429), RequestLimitReached),
        (httpx2.Response(502), GitHubUnreachable),
        (httpx2.Response(201, json={"id": None}), GitHubUnreachable),
    ],
)
def test_github_does_not_take_the_check(
    github: PrivateGitHub, answer: httpx2.Response, error: type[Exception]
) -> None:
    github.interrupt = lambda method, path: answer if method == "POST" else None
    with pytest.raises(error):
        _show(_many(1))


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx2.Response(404), AccessRefused),
        (httpx2.Response(200, json={}), GitHubUnreachable),
        (httpx2.Response(200, json={"check_runs": [{"id": 1}]}), GitHubUnreachable),
    ],
)
def test_if_we_cannot_look_for_an_earlier_check_we_do_not_write_a_second_one(
    github: PrivateGitHub, answer: httpx2.Response, error: type[Exception]
) -> None:
    github.interrupt = lambda method, path: answer if method == "GET" else None
    with pytest.raises(error):
        _show(_many(1))
    assert github.checks == []


def test_half_a_character_does_not_stop_the_check(github: PrivateGitHub) -> None:
    """It can't be sent as UTF-8, and YAML allows it."""
    _show(_check({"ci.yml": BAD.replace("octo/action@v1", '"octo/\\ud800ż@v1"')}))
    assert any("octo/?ż@v1" in note["message"] for note in github.checks[0]["notes"])


def test_half_a_character_in_a_file_name_does_not_stop_the_check(github: PrivateGitHub) -> None:
    _show(_check({"\ud800.yml": BAD}))
    assert {note["path"] for note in github.checks[0]["notes"]} == {"\ud800.yml"}
