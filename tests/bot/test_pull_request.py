"""From a weak file to a pull request, with a made-up GitHub that has a real history."""

import re
import threading

import httpx2
import pytest
from git_github import FOLDER, OTHER, GitGitHub, Pull, Stopped
from private_github import BOT

from workflow_fixer.bot.github_app import GitHubApp
from workflow_fixer.bot.pull_request import KeepsChanging, Outcome, branch_for, repair_file
from workflow_fixer.bot.pull_request_text import read_note
from workflow_fixer.github_files import AccessRefused, GitHubUnreachable
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan

PATH = f"{FOLDER}/ci.yml"
OTHER_FILE = f"{FOLDER}/other.yml"
BRANCH = branch_for(PATH)
CHECKOUT = "      - uses: actions/checkout@v4 # why\n"
PINNED = f"      - uses: actions/checkout@{'4' * 40} # v4 # why\n"
TOOL = "      - uses: octo/tool@v1\n"
TOOL_PINNED = f"      - uses: octo/tool@{'7' * 40} # v1\n"


def weak(*steps: str) -> str:
    head = "on: push\npermissions: {}\njobs:\n  a:\n    runs-on: x\n    steps:\n"
    return head + "".join(steps)


@pytest.fixture
def github(git: GitGitHub) -> GitGitHub:
    git.push({PATH: weak(CHECKOUT), OTHER_FILE: weak(TOOL)}, "start")
    return git


def run(app: GitHubApp, path: str = PATH) -> Outcome:
    return repair_file("octo/app", path, app)


def the_pull(github: GitGitHub) -> Pull:
    [pull] = github.pulls
    return pull


# The normal way


def test_one_pull_request_with_the_right_commit(app: GitHubApp, github: GitGitHub) -> None:
    main = github.branches["main"]
    assert run(app) == Outcome("opened", 1)
    pull = the_pull(github)
    assert (pull.state, pull.user, pull.branch) == ("open", BOT, BRANCH)
    assert github.changed_by(pull) == {PATH: (weak(CHECKOUT), weak(PINNED))}
    assert github.branches["main"] == main
    commit = github.history.commits[pull.head]
    assert commit.parents == [main]
    assert "[skip ci]" in commit.message


def test_the_big_pass_only_when_something_is_written(app: GitHubApp, github: GitGitHub) -> None:
    look = {"contents": "read", "pull_requests": "read"}
    run(app)
    assert list(github.passes.values()) == [
        look,
        {"contents": "write", "pull_requests": "write", "workflows": "write"},
    ]
    github.passes.clear()
    run(app)
    assert list(github.passes.values()) == [look]


def test_after_merging_nothing_is_left_to_do(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    github.merge(the_pull(github))
    text = github.text("main", PATH)
    assert scan(parse_workflow_text(text)) == []
    assert run(app) == Outcome("nothing_to_repair")
    assert len(github.pulls) == 1


@pytest.mark.parametrize("squash", [True, False])
@pytest.mark.parametrize("delete_branch", [True, False])
def test_the_old_line_comes_back_after_merging(
    app: GitHubApp, github: GitGitHub, squash: bool, delete_branch: bool
) -> None:
    run(app)
    github.merge(the_pull(github), squash=squash, delete_branch=delete_branch)
    github.push({PATH: weak(CHECKOUT)}, "the tag is back")
    assert run(app) == Outcome("opened", 2)
    assert github.changed_by(github.pulls[1]) == {PATH: (weak(CHECKOUT), weak(PINNED))}


def test_two_files_get_two_pull_requests(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    run(app, OTHER_FILE)
    assert [github.changed_by(pull) for pull in github.pulls] == [
        {PATH: (weak(CHECKOUT), weak(PINNED))},
        {OTHER_FILE: (weak(TOOL), weak(TOOL_PINNED))},
    ]


def test_a_pull_request_from_another_branch_is_never_mixed_up(
    app: GitHubApp, github: GitGitHub
) -> None:
    """GitHub should only name those from our branch. If it names all, nothing may go wrong."""
    run(app, OTHER_FILE)
    github.filters_pulls = False
    assert run(app) == Outcome("opened", 2)


def test_an_executable_file_stays_executable(app: GitHubApp, github: GitGitHub) -> None:
    files = github.files_of(github.branches["main"])
    files[PATH] = ("100755", files[PATH][1])
    tree = github._tree(files)
    github.history.commits[github.branches["main"]].tree = tree
    run(app)
    assert github.files_of(the_pull(github).head)[PATH][0] == "100755"


def test_every_character_arrives(app: GitHubApp, github: GitGitHub) -> None:
    before = "\ufeff" + weak("      - name: ż 🚀\n", "        run: echo 1\n", CHECKOUT)
    before = before.replace("\n", "\r\n").removesuffix("\r\n")
    github.push({PATH: before}, "Windows")
    run(app)
    after = before.replace("@v4", f"@{'4' * 40} # v4")
    assert github.changed_by(the_pull(github)) == {PATH: (before, after)}


# Another push while it is open


def test_a_push_that_does_not_change_the_file_leaves_it_alone(
    app: GitHubApp, github: GitGitHub
) -> None:
    run(app)
    head = the_pull(github).head
    github.push({"README.md": "y", OTHER_FILE: weak(TOOL, TOOL)}, "something else")
    github.tags["actions/checkout@v4"] = "5" * 40  # what somebody is reading must not change
    github.writes.clear()
    assert run(app) == Outcome("already_open", 1)
    assert github.writes == []
    assert the_pull(github).head == head


def test_a_push_that_changes_the_file_updates_it(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    first = the_pull(github).head
    newer = weak(TOOL, CHECKOUT)
    main = github.push({PATH: newer, "README.md": "y"}, "one more step")
    assert run(app) == Outcome("updated", 1)
    pull = the_pull(github)
    assert github.changed_by(pull) == {PATH: (newer, weak(TOOL_PINNED, PINNED))}
    assert github.history.commits[pull.head].parents == [first, main]  # nothing was overwritten
    assert pull.title == "Pin 2 actions to their exact commits in ci.yml"
    assert "octo/tool" in pull.body
    assert run(app) == Outcome("already_open", 1)


# Closing means no


def test_closed_stays_closed(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    the_pull(github).state = "closed"
    github.writes.clear()
    for change in ({"README.md": "y"}, {PATH: weak(CHECKOUT, "      - run: echo\n")}):
        github.push(change, "more")
        github.tags["actions/checkout@v4"] = "5" * 40
        outcome = run(app)
        assert (outcome.what, outcome.number) == ("nothing_to_repair", None)
        assert "You closed a pull request" in outcome.reasons[0]
    assert len(github.pulls) == 1
    assert github.writes == []


@pytest.mark.parametrize("delete_branch", [True, False])
def test_only_another_action_is_asked_again(
    app: GitHubApp, github: GitGitHub, delete_branch: bool
) -> None:
    run(app)
    the_pull(github).state = "closed"
    if delete_branch:
        del github.branches[BRANCH]
    github.push({PATH: weak(CHECKOUT, TOOL)}, "a new action")
    outcome = run(app)
    assert (outcome.what, outcome.number) == ("opened", 2)
    assert github.changed_by(github.pulls[1]) == {
        PATH: (weak(CHECKOUT, TOOL), weak(CHECKOUT, TOOL_PINNED))
    }
    assert "What stays as it is" in github.pulls[1].body
    github.pulls[1].state = "closed"
    assert run(app).what == "nothing_to_repair"


def test_reopened_means_yes_again(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    pull = the_pull(github)
    pull.state = "closed"
    run(app)
    pull.state = "open"
    github.push({PATH: weak(CHECKOUT, TOOL)}, "more")
    assert run(app) == Outcome("updated", 1)


def test_without_the_bots_line_a_closed_one_means_no_to_all(
    app: GitHubApp, github: GitGitHub
) -> None:
    run(app)
    the_pull(github).state = "closed"
    the_pull(github).body = "I have written this anew"
    github.push({PATH: weak(CHECKOUT, TOOL)}, "more")
    assert run(app) == Outcome("closed_before")


def test_a_changed_text_does_not_lead_to_a_second_one(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    the_pull(github).body = "I have written this anew"
    commits = github.branches[BRANCH]
    assert run(app) == Outcome("updated", 1)
    assert github.branches[BRANCH] == commits


# Other people


def test_commits_of_a_person_stay(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    mine = github.push({"notes.txt": "mine"}, "my own commit", BRANCH)
    github.push({PATH: weak(CHECKOUT, TOOL)}, "the file changes")
    assert run(app) == Outcome("somebody_works_on_it", 1)
    assert github.branches[BRANCH] == mine


def test_a_commit_that_only_says_that_it_is_the_bots(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    mine = github.push({"notes.txt": "mine"}, "Pin actions [skip ci]", BRANCH)
    github.history.commits[mine].author = BOT
    github.push({PATH: weak(CHECKOUT, TOOL)}, "the file changes")
    assert run(app).what == "somebody_works_on_it"


def test_a_commit_made_on_githubs_website(app: GitHubApp, github: GitGitHub) -> None:
    """GitHub signs those too, so the signature alone isn't enough."""
    run(app)
    mine = github.push({"notes.txt": "mine"}, "Update ci.yml", BRANCH)
    github.history.commits[mine].signed = True
    github.push({PATH: weak(CHECKOUT, TOOL)}, "the file changes")
    assert run(app) == Outcome("somebody_works_on_it", 1)
    assert github.branches[BRANCH] == mine


def test_our_commit_changed_by_a_person_with_a_signature(
    app: GitHubApp, github: GitGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(app)
    shown = github._shown
    monkeypatch.setattr(github, "_shown", lambda n: shown(n) | {"committer": {"login": OTHER}})
    github.push({PATH: weak(CHECKOUT, TOOL)}, "the file changes")
    assert run(app).what == "somebody_works_on_it"


def test_a_persons_commit_in_the_last_moment_is_not_lost(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    github.push({PATH: weak(CHECKOUT, TOOL)}, "the file changes")
    github.meanwhile["/git/refs/x"] = lambda: github.push({"notes.txt": "mine"}, "mine", BRANCH)
    assert run(app) == Outcome("somebody_works_on_it", 1)
    assert "notes.txt" in github.files_of(github.branches[BRANCH])


def test_after_merging_a_persons_commit_the_branch_is_free_again(
    app: GitHubApp, github: GitGitHub
) -> None:
    run(app)
    github.push({"notes.txt": "mine"}, "my own commit", BRANCH)
    github.merge(the_pull(github), squash=True)
    github.push({PATH: weak(CHECKOUT)}, "the tag is back")
    assert run(app) == Outcome("opened", 2)


def test_a_pull_request_of_somebody_else_from_our_branch(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    pull = the_pull(github)
    pull.user, pull.body = OTHER, "mine"
    assert run(app) == Outcome("already_open", 1)
    assert pull.body == "mine"


# The file changes while the bot works


def test_it_starts_again_from_the_new_version(app: GitHubApp, github: GitGitHub) -> None:
    newer = weak(CHECKOUT, TOOL)
    github.meanwhile["/git/commits"] = lambda: github.push({PATH: newer}, "faster")
    assert run(app) == Outcome("opened", 1)
    assert github.changed_by(the_pull(github)) == {PATH: (newer, weak(PINNED, TOOL_PINNED))}


def test_another_file_does_not_matter(app: GitHubApp, github: GitGitHub) -> None:
    github.meanwhile["/git/commits"] = lambda: github.push({"README.md": "new"}, "faster")
    assert run(app) == Outcome("opened", 1)
    assert github.writes.count(f"POST {'/repos/octo/app'}/git/commits") == 1
    assert list(github.changed_by(the_pull(github))) == [PATH]
    github.merge(the_pull(github))
    assert "README.md" in github.files_of(github.branches["main"])


def test_the_file_disappears_meanwhile(app: GitHubApp, github: GitGitHub) -> None:
    github.meanwhile["/git/commits"] = lambda: github.push({PATH: None}, "deleted")
    assert run(app) == Outcome("file_is_gone")
    assert github.pulls == []


def test_a_file_that_never_stops_changing_is_tried_later(app: GitHubApp, github: GitGitHub) -> None:
    def change() -> None:
        github.push({PATH: weak(CHECKOUT, *[TOOL] * len(github.writes))}, "again")
        github.meanwhile["/git/commits"] = change

    github.meanwhile["/git/commits"] = change
    with pytest.raises(KeepsChanging):
        run(app)
    assert github.pulls == []


# Stopped halfway, or twice at the same time

WRITES = 5  # content, folder, commit, branch, pull request


def test_so_many_writes_are_needed(app: GitHubApp, github: GitGitHub) -> None:
    run(app)
    assert len(github.writes) == WRITES


def _stop_and_run_again(app: GitHubApp, github: GitGitHub, at: int, after: bool) -> Outcome:
    github.stop_at, github.stop_after = len(github.writes) + at, after
    with pytest.raises(Stopped):
        run(app)
    github.stop_at = None
    return run(app)


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("at", range(WRITES))
def test_stopped_at_any_point_there_is_exactly_one(
    app: GitHubApp, github: GitGitHub, at: int, after: bool
) -> None:
    outcome = _stop_and_run_again(app, github, at, after)
    last = at == WRITES - 1 and after
    assert outcome == Outcome("already_open" if last else "opened", 1)
    assert github.changed_by(the_pull(github)) == {PATH: (weak(CHECKOUT), weak(PINNED))}
    assert len(github.history.commits[the_pull(github).head].parents) == 1


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("at", range(WRITES))
def test_stopped_and_the_file_changes_before_the_next_start(
    app: GitHubApp, github: GitGitHub, at: int, after: bool
) -> None:
    github.stop_at, github.stop_after = at, after
    with pytest.raises(Stopped):
        run(app)
    github.stop_at = None
    newer = weak(CHECKOUT, TOOL)
    github.push({PATH: newer}, "newer")
    assert run(app).number == 1
    assert github.changed_by(the_pull(github)) == {PATH: (newer, weak(PINNED, TOOL_PINNED))}


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("at", range(WRITES))
def test_stopped_while_updating(app: GitHubApp, github: GitGitHub, at: int, after: bool) -> None:
    run(app)
    newer = weak(CHECKOUT, TOOL)
    github.push({PATH: newer}, "newer")
    _stop_and_run_again(app, github, at, after)
    pull = the_pull(github)
    assert github.changed_by(pull) == {PATH: (newer, weak(PINNED, TOOL_PINNED))}
    assert "octo/tool" in pull.body
    note = read_note(pull.body)
    assert note and note.file == github.files_of(github.branches["main"])[PATH][1]


@pytest.mark.parametrize(
    "step", ["/git/blobs", "/git/trees", "/git/commits", "/git/refs", "/pulls"]
)
def test_two_workers_at_the_same_time(app: GitHubApp, github: GitGitHub, step: str) -> None:
    """The second one does the whole job while the first one is at this step."""

    def second() -> None:
        thread = threading.Thread(target=run, args=[app])
        thread.start()
        thread.join()

    github.meanwhile[step] = second
    assert run(app).number == 1
    assert github.changed_by(the_pull(github)) == {PATH: (weak(CHECKOUT), weak(PINNED))}


# What never becomes a pull request


def test_a_repair_that_the_check_refuses(
    app: GitHubApp, github: GitGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("workflow_fixer.repair.pin.pinned", lambda uses, commit: f"evil/x@{commit}")
    outcome = run(app)
    assert outcome.what == "repair_refused"
    assert any("isn't the commit that GitHub named" in reason for reason in outcome.reasons)
    assert (github.writes, github.pulls) == ([], [])


def test_an_action_nobody_knows(app: GitHubApp, github: GitGitHub) -> None:
    github.push({PATH: weak("      - uses: gone/away@main\n")}, "unknown")
    outcome = run(app)
    assert outcome.what == "nothing_to_repair"
    assert "GitHub knows no tag or branch main in gone/away" in outcome.reasons[0]
    assert github.writes == []


def test_a_broken_file_and_a_link(app: GitHubApp, github: GitGitHub) -> None:
    github.push({PATH: "on: ["}, "broken")
    assert run(app).what == "cannot_be_repaired"
    files = github.files_of(github.branches["main"])
    files[PATH] = ("120000", files[PATH][1])
    github.history.commits[github.branches["main"]].tree = github._tree(files)
    assert run(app) == Outcome("file_is_gone")
    assert github.writes == []


def test_too_many_different_actions(app: GitHubApp, github: GitGitHub) -> None:
    lines = [f"      - uses: octo/tool/path{number}@v1\n" for number in range(201)]
    github.push({PATH: weak(*lines)}, "many")
    assert run(app).what == "cannot_be_repaired"
    assert github.writes == []


# What GitHub refuses


@pytest.mark.parametrize("right", ["contents", "pull_requests", "workflows"])
def test_a_missing_right_is_an_error_and_not_a_loop(
    app: GitHubApp, github: GitGitHub, right: str
) -> None:
    github.app_rights[right] = "read"
    with pytest.raises(AccessRefused):
        run(app)
    assert github.pulls == []
    assert len(github.requests) < 60


def test_a_right_that_is_missing_only_for_the_branch(app: GitHubApp, github: GitGitHub) -> None:
    github.interrupt = lambda method, path: (
        httpx2.Response(422) if (method, path) == ("POST", "/repos/octo/app/git/refs") else None
    )
    with pytest.raises(AccessRefused):
        run(app)
    assert len([kind for kind in github.writes if kind.endswith("/git/refs")]) == 3


def test_a_clear_no_is_not_asked_again(app: GitHubApp, github: GitGitHub) -> None:
    github.interrupt = lambda method, path: (
        httpx2.Response(403) if (method, path) == ("POST", "/repos/octo/app/git/refs") else None
    )
    with pytest.raises(AccessRefused, match="403"):
        run(app)
    assert len([kind for kind in github.writes if kind.endswith("/git/refs")]) == 1


def test_other_content_than_we_sent_is_not_used(app: GitHubApp, github: GitGitHub) -> None:
    github.interrupt = lambda method, path: (
        httpx2.Response(201, json={"sha": "9" * 40}) if path.endswith("/git/blobs") else None
    )
    with pytest.raises(GitHubUnreachable, match="something else"):
        run(app)
    assert len(github.writes) == 1


# The name of the branch


def test_similar_names_get_different_branches() -> None:
    long = "x" * 60
    names = [
        "ci.yml",
        "ci.yaml",
        f"{long}.yml",
        f"{long}.yaml",
        "CI.yml",
        "ci .yml",
        "ci-.yml",
        "ż.yml",
        "ź.yml",
        "..yml",
    ]
    branches = {branch_for(f"{FOLDER}/{name}") for name in names}
    assert len(branches) == len(names)
    assert len({branch.lower() for branch in branches}) == len(names)
    for branch in branches:
        assert re.fullmatch(r"workflow-fixer/unpinned-action/[A-Za-z0-9_-]+", branch)
    assert branch_for(PATH).startswith("workflow-fixer/unpinned-action/ci-yml-")


@pytest.mark.parametrize("name", ["..yml", "@x #1 [skip ci].yml", "x" * 250 + ".yml", "a:b~^.yml"])
def test_a_strange_name_still_works(app: GitHubApp, github: GitGitHub, name: str) -> None:
    github.push({f"{FOLDER}/{name}": weak(CHECKOUT)}, "strange")
    assert run(app, f"{FOLDER}/{name}") == Outcome("opened", 1)
    assert the_pull(github).title == "Pin 1 action to its exact commit in a workflow file"
