"""A fake GitHub answers here. These tests never use the internet."""

import httpx2
import pytest

from workflow_fixer.github_files import (
    GitHubUnreachable,
    Lookup,
    RequestLimitReached,
    TooBig,
    Version,
    connection,
    find_commits,
    is_ref,
)

API = "https://api.github.com/repos/actions/checkout/git"
ONE, TWO, TAG = "1" * 40, "2" * 40, "a" * 40
V4 = Version("actions/checkout", "v4")


def points_to(kind: str, sha: str) -> httpx2.Response:
    return httpx2.Response(200, json={"object": {"type": kind, "sha": sha}})


class FakeGitHub(httpx2.AsyncBaseTransport):
    def __init__(self, answers: dict[str, httpx2.Response]) -> None:
        self.answers = answers
        self.asked: list[str] = []
        self.passes: set[str | None] = set()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(str(request.url))
        self.passes.add(request.headers.get("authorization"))
        return self.answers.get(str(request.url), httpx2.Response(404))


@pytest.fixture(autouse=True)
def no_token_from_this_computer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(connection.TOKEN_VARIABLE, raising=False)


def ask(version: Version, answers: dict[str, httpx2.Response]) -> Lookup:
    return find_commits([version], transport=FakeGitHub(answers))[version]


def test_a_simple_tag() -> None:
    assert ask(V4, {f"{API}/ref/tags/v4": points_to("commit", ONE)}) == Lookup(ONE)


def test_an_annotated_tag_gives_the_commit_and_not_the_number_of_the_tag() -> None:
    answers = {
        f"{API}/ref/tags/v4": points_to("tag", TAG),
        f"{API}/tags/{TAG}": points_to("commit", ONE),
    }
    assert ask(V4, answers) == Lookup(ONE)


def test_tags_that_point_to_each_other_end() -> None:
    answers = {f"{API}/ref/tags/v4": points_to("tag", TAG)}
    github = FakeGitHub(answers)
    github.answers[f"{API}/tags/{TAG}"] = points_to("tag", TAG)
    with pytest.raises(GitHubUnreachable):
        find_commits([V4], transport=github)
    assert len(github.asked) < 10


def test_a_branch_also_with_a_slash() -> None:
    version = Version("actions/checkout", "releases/v4")
    answers = {f"{API}/ref/heads/releases/v4": points_to("commit", ONE)}
    assert ask(version, answers) == Lookup(ONE)


def test_a_tag_and_a_branch_with_the_same_name() -> None:
    tag = f"{API}/ref/tags/v4"
    branch = f"{API}/ref/heads/v4"
    same = ask(V4, {tag: points_to("commit", ONE), branch: points_to("commit", ONE)})
    different = ask(V4, {tag: points_to("commit", ONE), branch: points_to("commit", TWO)})

    assert same.commit == ONE
    assert different.commit is None
    assert "a tag and a branch called v4" in different.problem


def test_the_long_name_asks_only_for_the_tag() -> None:
    version = Version("actions/checkout", "refs/tags/v4")
    answers = {
        f"{API}/ref/tags/v4": points_to("commit", ONE),
        f"{API}/ref/heads/v4": points_to("commit", TWO),
    }
    assert ask(version, answers) == Lookup(ONE)


def test_a_missing_version_is_a_reason_and_no_crash() -> None:
    answer = ask(V4, {})
    assert answer.commit is None
    assert "no tag or branch v4 in actions/checkout" in answer.problem


def test_the_same_version_is_asked_for_once() -> None:
    github = FakeGitHub({f"{API}/ref/tags/v4": points_to("commit", ONE)})
    assert find_commits([V4, V4], transport=github) == {V4: Lookup(ONE)}
    assert sorted(github.asked) == [f"{API}/ref/heads/v4", f"{API}/ref/tags/v4"]


def test_nothing_wanted_asks_nobody() -> None:
    github = FakeGitHub({})
    assert find_commits([], transport=github) == {}
    assert github.asked == []


def test_too_many_versions() -> None:
    with pytest.raises(TooBig, match="51 different"):
        find_commits([Version("a/b", f"v{n}") for n in range(51)], transport=FakeGitHub({}))


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(200, content=b"no json"),
        httpx2.Response(200, json=[]),
        httpx2.Response(200, json={"object": {"type": "commit"}}),
        points_to("commit", "1234567"),
        points_to("commit", "A" * 40),
        points_to("tree", ONE),
        httpx2.Response(302, headers={"location": "https://evil.example/"}),
        httpx2.Response(500),
    ],
)
def test_a_strange_answer_is_never_used(answer: httpx2.Response) -> None:
    with pytest.raises(GitHubUnreachable):
        ask(V4, {f"{API}/ref/tags/v4": answer})


def test_the_limit_of_github() -> None:
    used_up = httpx2.Response(403, headers={"x-ratelimit-remaining": "0"})
    with pytest.raises(RequestLimitReached):
        ask(V4, {f"{API}/ref/tags/v4": used_up})


def test_the_token_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(connection.TOKEN_VARIABLE, "not_a_real_token")
    github = FakeGitHub({f"{API}/ref/tags/v4": points_to("commit", ONE)})
    find_commits([V4], transport=github)
    assert github.passes == {"Bearer not_a_real_token"}


@pytest.mark.parametrize(
    "ref",
    ["", "../x", "a/../b", "a..b", "/a", "a/", "a//b", ".a", "a/.b", "a b", "a\n", "a#b", "a?b"]
    + ["a%2e", "${{ x }}", "a@b", "ż", "a\u200b", "a" * 201],
)
def test_dangerous_versions_are_not_asked_for(ref: str) -> None:
    assert not is_ref(ref)
    with pytest.raises(ValueError, match="not a version"):
        find_commits([Version("a/b", ref)], transport=FakeGitHub({}))


@pytest.mark.parametrize("ref", ["v4", "main", "v1.2.3-rc.1+build", "releases/v1", "refs/tags/v4"])
def test_normal_versions(ref: str) -> None:
    assert is_ref(ref)
