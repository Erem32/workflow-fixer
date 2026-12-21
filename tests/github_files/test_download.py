"""A fake GitHub answers here. These tests never use the internet."""

import asyncio
import logging
import time
import traceback
from collections.abc import AsyncIterator, Callable

import httpx2
import pytest

from workflow_fixer.github_files import (
    AccessRefused,
    DownloadError,
    GitHubUnreachable,
    InvalidProject,
    NoWorkflows,
    ProjectNotFound,
    RequestLimitReached,
    TooBig,
    connection,
    download_workflows,
)
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text

LIST = "https://api.github.com/repos/pallets/flask/contents/.github/workflows"
PROJECT = "https://api.github.com/repos/pallets/flask"
RAW = "https://raw.githubusercontent.com/pallets/flask/main/.github/workflows/"
COMMIT = "3d3c42e5aac5ba805825da76410c181273ba90b1"


class FakeGitHub(httpx2.AsyncBaseTransport):
    """Answers known addresses, 404 for all others, and remembers what was asked."""

    def __init__(self, answers: dict[str, httpx2.Response]) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.passes: list[tuple[str, str | None]] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(str(request.url))
        self.passes.append((request.url.host, request.headers.get("authorization")))
        return self.answers.get(str(request.url), httpx2.Response(404))


@pytest.fixture(autouse=True)
def no_token_from_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(connection.TOKEN_VARIABLE, raising=False)


def _entry(name: str, size: int = 10, kind: str = "file") -> dict[str, object]:
    return {
        "name": name,
        "path": f".github/workflows/{name}",
        "size": size,
        "type": kind,
        "download_url": None if kind == "dir" else RAW + name,
    }


def _project_with(files: dict[str, bytes]) -> FakeGitHub:
    entries = [_entry(name, len(content)) for name, content in files.items()]
    return FakeGitHub(
        {LIST: httpx2.Response(200, json=entries)}
        | {RAW + name: httpx2.Response(200, content=content) for name, content in files.items()}
    )


def test_returns_path_and_text_sorted_by_path() -> None:
    github = _project_with({"tests.yaml": b"on: push", "lock.yml": "name: ż".encode()})

    files = download_workflows("pallets/flask", transport=github)

    assert list(files.items()) == [
        (".github/workflows/lock.yml", "name: ż"),
        (".github/workflows/tests.yaml", "on: push"),
    ]


def test_only_one_request_counts_towards_the_hourly_limit() -> None:
    github = _project_with({"a.yml": b"1", "b.yml": b"2"})

    download_workflows("https://github.com/pallets/flask", transport=github)

    assert [url for url in github.asked if url.startswith("https://api.")] == [LIST]


@pytest.mark.parametrize(
    "project",
    [
        "",
        "flask",
        "pallets/flask/issues",
        "pallets/flask/",
        " pallets/flask",
        "pallets/flask\n",
        "pallets/..",
        "pallets/.",
        "../flask",
        "pallets/flask?x=1",
        "pallets/flask#x",
        "pallets/%2e%2e",
        "pallets\\flask",
        "pallets/fläsk",
        "x@evil.example/flask",
        "http://github.com/pallets/flask",
        "https://github.com.evil.example/pallets/flask",
        "https://evil.example/pallets/flask",
        "https://github.com@evil.example/flask",
        "https://github.com/https://github.com/pallets/flask",
        "a" * 40 + "/flask",
        "pallets/" + "a" * 101,
    ],
)
def test_anything_but_a_project_is_refused_before_a_request(project: str) -> None:
    github = FakeGitHub({})

    with pytest.raises(InvalidProject, match="owner/name"):
        download_workflows(project, transport=github)

    assert github.asked == []


def test_a_commit_is_asked_for_exactly() -> None:
    github = _project_with({"a.yml": b"1"})
    github.answers[f"{LIST}?ref={COMMIT}"] = github.answers.pop(LIST)

    assert download_workflows("pallets/flask", COMMIT, transport=github)
    assert github.asked[0] == f"{LIST}?ref={COMMIT}"


@pytest.mark.parametrize("ref", ["", "main", "a&b=c", COMMIT.upper(), COMMIT + "\n"])
def test_a_ref_that_is_no_full_commit_id_is_refused(ref: str) -> None:
    with pytest.raises(ValueError, match="commit ID"):
        download_workflows("pallets/flask", ref, transport=FakeGitHub({}))


def test_only_yaml_files_directly_in_the_folder_count() -> None:
    names = ["a.yml", "b.yaml", "c.YML", "README.md", "yml"]
    entries = [*map(_entry, names), _entry("folder.yml", kind="dir")]
    github = FakeGitHub(
        {LIST: httpx2.Response(200, json=entries)}
        | {RAW + name: httpx2.Response(200, content=b"x") for name in names}
    )

    files = download_workflows("pallets/flask", transport=github)

    assert list(files) == [".github/workflows/a.yml", ".github/workflows/b.yaml"]


# Nothing found


def test_missing_project() -> None:
    with pytest.raises(ProjectNotFound, match="public project called pallets/flask"):
        download_workflows("pallets/flask", transport=FakeGitHub({}))


def test_missing_commit() -> None:
    github = FakeGitHub({PROJECT: httpx2.Response(200, json={})})
    with pytest.raises(ProjectNotFound, match=f"commit {COMMIT}"):
        download_workflows("pallets/flask", COMMIT, transport=github)


@pytest.mark.parametrize(
    "answers",
    [
        {PROJECT: httpx2.Response(200, json={})},  # no folder
        {LIST: httpx2.Response(200, json=[_entry("README.md")])},  # no workflow in it
        {LIST: httpx2.Response(200, json=_entry("workflows"))},  # a file instead of a folder
    ],
)
def test_no_workflows_is_not_called_safe(answers: dict[str, httpx2.Response]) -> None:
    with pytest.raises(NoWorkflows, match="nothing was checked.*doesn't say whether"):
        download_workflows("pallets/flask", transport=FakeGitHub(answers))


# Limits


def test_the_limits_themselves_are_still_allowed() -> None:
    files = {f"{number}.yml": b"x" * 10_000 for number in range(100)}
    assert len(download_workflows("pallets/flask", transport=_project_with(files))) == 100


def test_too_many_files_are_not_downloaded() -> None:
    github = _project_with({f"{number}.yml": b"x" for number in range(101)})

    with pytest.raises(TooBig, match="101 workflow files. The limit is 100"):
        download_workflows("pallets/flask", transport=github)

    assert github.asked == [LIST]


def test_a_list_that_github_cut_off_is_refused() -> None:
    entries = [_entry(f"{number}.txt") for number in range(1_000)]
    github = FakeGitHub({LIST: httpx2.Response(200, json=entries)})
    with pytest.raises(TooBig, match="too many files"):
        download_workflows("pallets/flask", transport=github)


def test_too_much_text_is_not_downloaded() -> None:
    github = _project_with({"a.yml": b"x" * 600_000, "b.yml": b"x" * 400_001})

    with pytest.raises(TooBig, match="1 MB"):
        download_workflows("pallets/flask", transport=github)

    assert github.asked == [LIST]


class Stream(httpx2.AsyncByteStream):
    """An answer that never ends, and counts how much of it was taken."""

    def __init__(self, piece: bytes, pause: float = 0) -> None:
        self.piece, self.pause, self.sent = piece, pause, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            await asyncio.sleep(self.pause)
            self.sent += len(self.piece)
            yield self.piece


def test_a_file_bigger_than_github_said_is_stopped_in_the_middle() -> None:
    endless = Stream(b"x" * 10_000)
    github = _project_with({"a.yml": b"small"})
    github.answers[RAW + "a.yml"] = httpx2.Response(200, stream=endless)

    with pytest.raises(TooBig, match="1 MB"):
        download_workflows("pallets/flask", transport=github)

    assert endless.sent == 1_010_000


def test_the_time_limit_covers_the_whole_download(monkeypatch: pytest.MonkeyPatch) -> None:
    # Every piece arrives quickly, so a limit per piece would never stop this one.
    monkeypatch.setattr(connection, "TIME_LIMIT_SECONDS", 0.2)
    github = _project_with({"a.yml": b"small"})
    github.answers[RAW + "a.yml"] = httpx2.Response(200, stream=Stream(b"x", pause=0.01))

    start = time.monotonic()
    with pytest.raises(GitHubUnreachable, match="longer than 0.2 seconds"):
        download_workflows("pallets/flask", transport=github)
    assert time.monotonic() - start < 2


# Redirects


def _redirect(to: str) -> httpx2.Response:
    return httpx2.Response(301, headers={"location": to})


def test_a_renamed_project_is_followed() -> None:
    github = _project_with({"a.yml": b"on: push"})
    new_address = "https://api.github.com/repositories/596892/contents/.github/workflows"
    github.answers[new_address] = github.answers[LIST]
    github.answers[LIST] = _redirect("/repositories/596892/contents/.github/workflows")

    assert download_workflows("pallets/flask", transport=github)


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example/x",
        "http://api.github.com/x",
        "http://169.254.169.254/metadata",
        "//localhost/x",
        "https://api.github.com:8080/x",
        "https://name@api.github.com/x",
        "file:///etc/passwd",
        LIST,  # in a circle
    ],
)
def test_a_redirect_never_leaves_github_or_runs_in_a_circle(target: str) -> None:
    github = FakeGitHub({LIST: _redirect(target)})

    with pytest.raises(GitHubUnreachable, match="unexpected answer"):
        download_workflows("pallets/flask", transport=github)

    assert set(github.asked) == {LIST}
    assert len(github.asked) <= 4


def test_a_download_address_outside_github_is_refused() -> None:
    entry = _entry("a.yml") | {"download_url": "https://evil.example/a.yml"}
    github = FakeGitHub({LIST: httpx2.Response(200, json=[entry])})

    with pytest.raises(GitHubUnreachable):
        download_workflows("pallets/flask", transport=github)

    assert github.asked == [LIST]


# GitHub says no


def test_the_hourly_limit_says_when_to_come_back() -> None:
    headers = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + 1_800)}
    github = FakeGitHub({LIST: httpx2.Response(403, headers=headers)})
    with pytest.raises(RequestLimitReached, match="hourly limit.*in about 30 minutes"):
        download_workflows("pallets/flask", transport=github)


@pytest.mark.parametrize(
    ("status", "headers", "when"),
    [
        (429, {}, "later"),
        (429, {"retry-after": "60"}, "in about a minute"),
        (403, {"retry-after": "nonsense"}, "later"),
    ],
)
def test_other_limits(status: int, headers: dict[str, str], when: str) -> None:
    github = FakeGitHub({LIST: httpx2.Response(status, headers=headers)})
    with pytest.raises(RequestLimitReached, match=f"Try again {when}"):
        download_workflows("pallets/flask", transport=github)


def test_a_blocked_project_is_not_called_a_limit() -> None:
    headers = {"x-ratelimit-remaining": "42"}
    github = FakeGitHub({LIST: httpx2.Response(403, headers=headers)})
    with pytest.raises(ProjectNotFound, match="blocked"):
        download_workflows("pallets/flask", transport=github)


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(500),
        httpx2.Response(200, content=b"<html>"),
        httpx2.Response(200, json=[{"name": "a.yml"}]),
        httpx2.Response(200, json=["a.yml"]),
    ],
)
def test_a_strange_answer(answer: httpx2.Response) -> None:
    with pytest.raises(GitHubUnreachable):
        download_workflows("pallets/flask", transport=FakeGitHub({LIST: answer}))


def test_a_file_that_disappears_is_not_left_out_silently() -> None:
    github = _project_with({"a.yml": b"1", "b.yml": b"2"})
    del github.answers[RAW + "b.yml"]
    with pytest.raises(GitHubUnreachable, match="disappeared"):
        download_workflows("pallets/flask", transport=github)


@pytest.mark.parametrize("error", [httpx2.ConnectError, httpx2.ReadTimeout])
def test_no_connection(error: Callable[[str], Exception]) -> None:
    class Offline(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            raise error("secret detail")

    with pytest.raises(GitHubUnreachable, match="can't be reached") as caught:
        download_workflows("pallets/flask", transport=Offline())
    assert "secret detail" not in str(caught.value)


def test_a_file_that_is_not_utf8_is_passed_on_and_fails_alone() -> None:
    broken = "on: push # zażółć".encode("cp1250")
    github = _project_with({"bad.yml": broken, "good.yml": b"on: push"})

    files = download_workflows("pallets/flask", transport=github)

    assert files[".github/workflows/good.yml"] == "on: push"
    with pytest.raises(WorkflowParseError, match="special characters are not allowed"):
        parse_workflow_text(files[".github/workflows/bad.yml"])


# The optional token

FAKE_TOKEN = "not_a_real_token_123"


@pytest.fixture
def token(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(connection.TOKEN_VARIABLE, FAKE_TOKEN + "\n")  # as pasted from a file
    return f"Bearer {FAKE_TOKEN}"


def test_without_a_token_none_is_sent() -> None:
    github = _project_with({"a.yml": b"1"})
    download_workflows("pallets/flask", transport=github)
    assert github.passes == [("api.github.com", None), ("raw.githubusercontent.com", None)]


def test_only_the_api_gets_the_token(token: str) -> None:
    github = _project_with({"a.yml": b"1"})
    download_workflows("pallets/flask", transport=github)
    assert github.passes == [("api.github.com", token), ("raw.githubusercontent.com", None)]


def test_a_redirect_takes_the_token_only_to_the_api(token: str) -> None:
    github = _project_with({"a.yml": b"1"})
    moved = "https://api.github.com/repositories/1/contents/.github/workflows"
    elsewhere = "https://raw.githubusercontent.com/list"
    github.answers[elsewhere] = github.answers[LIST]
    github.answers[LIST] = _redirect(moved)
    github.answers[moved] = _redirect(elsewhere)

    download_workflows("pallets/flask", transport=github)

    assert github.passes == [
        ("api.github.com", token),
        ("api.github.com", token),
        ("raw.githubusercontent.com", None),
        ("raw.githubusercontent.com", None),
    ]


def test_a_redirect_out_of_github_gets_no_token(token: str) -> None:
    github = FakeGitHub({LIST: _redirect("https://evil.example/x")})
    with pytest.raises(GitHubUnreachable):
        download_workflows("pallets/flask", transport=github)
    assert github.passes == [("api.github.com", token)]


class _RefusesTheToken(FakeGitHub):
    def __init__(self, answers: dict[str, httpx2.Response], status: int) -> None:
        super().__init__(answers)
        self.status = status

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        answer = await super().handle_async_request(request)
        return httpx2.Response(self.status) if "authorization" in request.headers else answer


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_token_does_not_stop_the_website(
    token: str, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    github = _RefusesTheToken(_project_with({"a.yml": b"1"}).answers, status)

    assert download_workflows("pallets/flask", transport=github)

    assert [sent for _, sent in github.passes] == [token, None, None]
    assert "refused the token" in caplog.text


def test_a_used_up_limit_is_not_a_refused_token(token: str) -> None:
    headers = {"x-ratelimit-remaining": "0"}
    github = FakeGitHub({LIST: httpx2.Response(403, headers=headers)})
    with pytest.raises(RequestLimitReached):
        download_workflows("pallets/flask", transport=github)
    assert len(github.asked) == 1


@pytest.mark.parametrize("value", [FAKE_TOKEN, FAKE_TOKEN + "\nX: 1", FAKE_TOKEN + "ż"])
def test_the_token_is_never_in_logs_or_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    monkeypatch.setenv(connection.TOKEN_VARIABLE, value)
    caplog.set_level(logging.DEBUG)

    for status in (401, 403, 429, 500):
        with pytest.raises(DownloadError) as caught:
            download_workflows(
                "pallets/flask", transport=FakeGitHub({LIST: httpx2.Response(status)})
            )
        shown = "".join(traceback.format_exception(caught.value))
        assert FAKE_TOKEN not in shown + repr(caught.value)

    assert caplog.records
    assert FAKE_TOKEN not in caplog.text


def test_a_token_with_too_many_rights_opens_no_private_project(token: str) -> None:
    entry = _entry("a.yml") | {"download_url": RAW + "a.yml?token=ABC"}
    github = FakeGitHub({LIST: httpx2.Response(200, json=[entry])})

    with pytest.raises(ProjectNotFound, match="a public project called pallets/flask"):
        download_workflows("pallets/flask", transport=github)

    assert github.asked == [LIST]


@pytest.mark.parametrize("value", [FAKE_TOKEN + "\nX: 1", FAKE_TOKEN + "ż", "two words"])
def test_something_that_is_no_token_is_not_sent(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str
) -> None:
    monkeypatch.setenv(connection.TOKEN_VARIABLE, value)
    github = _project_with({"a.yml": b"1"})

    assert download_workflows("pallets/flask", transport=github)

    assert {sent for _, sent in github.passes} == {None}
    assert "is not a GitHub token" in caplog.text


# The bot's pass

PASS = "ghs_made.up-pass"
SHA = "a" * 40
BLOB = f"https://api.github.com/repos/pallets/flask/git/blobs/{SHA}"


def _private_project() -> FakeGitHub:
    entry = _entry("a.yml") | {"download_url": RAW + "a.yml?token=ABC", "sha": SHA}
    return FakeGitHub(
        {LIST: httpx2.Response(200, json=[entry]), BLOB: httpx2.Response(200, content=b"on: push")}
    )


def test_with_the_pass_a_private_project_comes_from_the_api(token: str) -> None:
    github = _private_project()
    files = download_workflows("pallets/flask", access=PASS, transport=github)
    assert files == {".github/workflows/a.yml": "on: push"}
    assert github.asked == [LIST, BLOB]  # no key in an address
    assert github.passes == [("api.github.com", f"Bearer {PASS}")] * 2  # and not the other token


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_pass_is_an_error_and_not_a_missing_project(status: int) -> None:
    github = _RefusesTheToken({}, status)
    with pytest.raises(AccessRefused, match=str(status)):
        download_workflows("pallets/flask", access=PASS, transport=github)
    assert github.passes == [("api.github.com", f"Bearer {PASS}")]


def test_a_redirect_takes_the_pass_only_to_the_api() -> None:
    github = _private_project()
    github.answers[LIST] = _redirect("https://raw.githubusercontent.com/list")
    with pytest.raises(DownloadError):
        download_workflows("pallets/flask", access=PASS, transport=github)
    assert ("raw.githubusercontent.com", None) in github.passes
    assert ("raw.githubusercontent.com", f"Bearer {PASS}") not in github.passes


@pytest.mark.parametrize("sha", ["", "main", "../../x", SHA + "?x", None, 7])
def test_a_strange_file_number_is_never_asked_for(sha: object) -> None:
    entry = _entry("a.yml") | {"sha": sha}
    github = FakeGitHub({LIST: httpx2.Response(200, json=[entry])})
    with pytest.raises(GitHubUnreachable):
        download_workflows("pallets/flask", access=PASS, transport=github)
    assert github.asked == [LIST]


def test_the_limits_also_count_for_private_projects() -> None:
    github = _private_project()
    github.answers[BLOB] = httpx2.Response(200, stream=Stream(b"x" * 10_000))
    with pytest.raises(TooBig, match="1 MB"):
        download_workflows("pallets/flask", access=PASS, transport=github)
