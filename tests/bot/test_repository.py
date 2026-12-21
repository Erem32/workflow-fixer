"""The limits that GitHub can't set: which branch, which file, and nothing by force."""

from typing import Any

import httpx2
import pytest
from git_github import GitGitHub
from private_github import BOT

from workflow_fixer.bot.github_app import WRITE, GitHubApp
from workflow_fixer.bot.repository import File, Main, Repository, is_workflow_file
from workflow_fixer.github_files import GitHubUnreachable, ProjectNotFound

PATH = ".github/workflows/ci.yml"
OURS = "workflow-fixer/unpinned-action/ci-yml-0123456789"
MAIN = Main("main", "a" * 40, "b" * 40)
FILE = File("x", "c" * 40, "100644")


@pytest.fixture
def repository(app: GitHubApp, git: GitGitHub) -> Repository:
    git.push({PATH: "on: push"}, "start")
    signed_in = app.sign_in("octo/app", WRITE)
    return Repository("octo/app", signed_in.access, signed_in.login)


@pytest.mark.parametrize(
    "branch",
    ["main", "", "workflow-fixer", "workflow-fixer/", "workflow-fixer/../main", "x/" + OURS]
    + [OURS + end for end in ("/x", "\n", "?x", "#x", " ", "..")],
)
def test_only_the_bots_branches(repository: Repository, git: GitGitHub, branch: str) -> None:
    git.requests.clear()
    for action in (
        lambda: repository.move(branch, "a" * 40, exists=True),
        lambda: repository.move(branch, "a" * 40, exists=False),
        lambda: repository.open(branch, MAIN, "x", "x"),
        lambda: repository.head(branch),
        lambda: repository.pull_requests(branch),
    ):
        with pytest.raises(ValueError, match="one of the bot's branches"):
            action()
    assert (git.writes, git.requests) == ([], [])


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        ".github/workflows/README.md",
        ".github/ci.yml",
        ".github/workflows/../ci.yml",
        ".github/workflows/x/ci.yml",
        "x/.github/workflows/ci.yml",
        "/.github/workflows/ci.yml",
        ".github/workflows/c\ni.yml",
        ".github/workflows/\ud800.yml",
    ],
)
def test_only_workflow_files(repository: Repository, git: GitGitHub, path: str) -> None:
    assert not is_workflow_file(path)
    with pytest.raises(ValueError, match="only works in"):
        repository.file("a" * 40, path)
    main = repository.main()
    with pytest.raises(ValueError, match="only works in"):
        repository.commit(main, [main.commit], path, FILE, "x", "x")
    assert not any("trees" in kind for kind in git.writes)


def test_there_is_no_way_to_merge_close_or_delete() -> None:
    verbs = {name for name in vars(Repository) if not name.startswith("_")}
    reading = {"project", "access", "login", "main", "file", "head", "pull_requests"}
    assert verbs - reading == {"commit", "move", "open", "change_text"}


def test_the_pass_is_not_shown(repository: Repository) -> None:
    assert repository.access not in repr(repository)
    assert repository.login == BOT


def test_another_name_would_change_the_address() -> None:
    with pytest.raises(ValueError, match="owner/name"):
        Repository("https://github.com/octo/app", "x", BOT)


def test_a_missing_file_folder_and_project(repository: Repository, git: GitGitHub) -> None:
    tree = repository.main().tree
    assert repository.file(tree, ".github/workflows/other.yml") is None
    git.push({PATH: None}, "no folder")
    assert repository.file(repository.main().tree, PATH) is None
    git.interrupt = lambda method, path: httpx2.Response(404)
    with pytest.raises(ProjectNotFound):
        repository.main()


@pytest.mark.parametrize(
    "answer",
    [b"<html>", b"[]", b"{}", b"null", b'"x"', b'[{"sha": 1}]', b'{"default_branch": 5}'],
)
def test_strange_answers_mean_try_again_later(
    repository: Repository, git: GitGitHub, answer: bytes
) -> None:
    git.interrupt = lambda method, path: httpx2.Response(200, content=answer)
    actions: list[Any] = [
        repository.main,
        lambda: repository.file("a" * 40, PATH),
        lambda: repository.head(OURS),
        lambda: repository.commit(MAIN, [MAIN.commit], PATH, FILE, "x", "x"),
        lambda: repository.open(OURS, MAIN, "x", "x"),
    ]
    if answer != b"[]":  # no pull request at all is a normal answer
        actions.append(lambda: repository.pull_requests(OURS))
    for action in actions:
        with pytest.raises((GitHubUnreachable, ProjectNotFound)):
            action()


def test_a_list_that_was_cut_off_is_not_used(repository: Repository, git: GitGitHub) -> None:
    git.interrupt = lambda method, path: (
        httpx2.Response(200, json={"tree": [], "truncated": True}) if "/trees/" in path else None
    )
    with pytest.raises(GitHubUnreachable):
        repository.file(repository.main().tree, PATH)
