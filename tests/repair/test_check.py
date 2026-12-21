"""Every test here hands in a repair that is wrong in one way. `check` must say why."""

import pytest

from workflow_fixer.models import Finding
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair import check

SHA, OTHER = "1" * 40, "2" * 40
COMMITS = {"actions/checkout@v4": SHA}

BEFORE = """\
# The tests of this project
on: push
permissions: {contents: read}
jobs:
  test:
    runs-on: ubuntu-latest
    timeout-minutes: 1
    steps:
      - uses: actions/checkout@v4 # the code
        with:
          fetch-depth: 1
      - run: echo "actions/checkout@v4"
"""
OLD = "actions/checkout@v4 # the code"
GOOD = BEFORE.replace(OLD, f"actions/checkout@{SHA} # v4 # the code")


def unpinned(text: str) -> list[Finding]:
    return [f for f in scan(parse_workflow_text(text)) if f.rule_id == "unpinned-action"]


def judge(after: str, before: str = BEFORE, commits: dict[str, str] | None = None) -> str:
    return "\n".join(check(before, after, unpinned(before), commits or COMMITS))


def changed(old: str, new: str, text: str = GOOD) -> str:
    assert old in text, "this test would change nothing"
    return text.replace(old, new, 1)


def test_a_good_repair_with_and_without_the_old_version_behind_it() -> None:
    assert judge(GOOD) == ""
    assert judge(changed(" # v4", "")) == ""


@pytest.mark.parametrize("end", ["", "\n", "\r\n", " ", " # v4", " # v4 # v4"])
def test_the_place_may_be_at_the_very_end(end: str) -> None:
    before = "on: push\npermissions: {}\njobs:\n  a:\n    uses: a/b/c.yml@v4" + end
    commits = {"a/b/c.yml@v4": SHA}
    with_version = changed("@v4", f"@{SHA} # v4", before)

    assert judge(with_version, before, commits) == ""
    assert judge(changed("@v4", f"@{SHA}", before), before, commits) == ""
    assert "more than" in judge(with_version + " # v4 # v4", before, commits)


# 1. It is still a readable workflow.
@pytest.mark.parametrize("after", ["", "on: [push", "just text", GOOD + "\t- x: 'y", "on: push\n"])
def test_an_unreadable_file(after: str) -> None:
    assert "isn't a readable workflow" in judge(after)


# 2. The problem is gone, and there is no new one.
def test_nothing_was_repaired() -> None:
    assert "still there: actions/checkout@v4" in judge(BEFORE)


def test_a_new_problem() -> None:
    after = changed('echo "', 'echo "${{ github.event.issue.title }} ')
    assert "a problem is new: github.event.issue.title" in judge(after)


def test_the_same_problem_at_another_place_is_new() -> None:
    assert "is new: actions/checkout@v4" in judge(GOOD + "      - uses: actions/checkout@v4\n")


# 3. As data, only the pinned value has changed.
@pytest.mark.parametrize(
    ("old", "new", "where"),
    [
        ("fetch-depth: 1", "fetch-depth: 0", "jobs.test.steps.1.with.fetch-depth"),
        ("fetch-depth: 1", "fetch-depth: '1'", "jobs.test.steps.1.with.fetch-depth"),
        ("fetch-depth: 1", "fetch-depth: true", "jobs.test.steps.1.with.fetch-depth"),
        ("timeout-minutes: 1", "timeout-minutes: 1.0", "jobs.test.timeout-minutes"),
        ("contents: read", "contents: write", "permissions.contents"),
        ("on: push", "on: pull_request", "True"),  # YAML reads the word `on` as True
        ("ubuntu-latest", "self-hosted", "jobs.test.runs-on"),
        ("echo", "curl", "jobs.test.steps.2.run"),
        ("    timeout-minutes: 1\n", "", "jobs.test"),
        ("jobs:", "env: {A: b}\njobs:", "the whole file"),
    ],
)
def test_another_value_has_changed(old: str, new: str, where: str) -> None:
    reasons = judge(changed(old, new)).split("\n")
    assert f"something else has changed: {where}" in reasons


def test_a_step_is_missing_or_added() -> None:
    last = GOOD[GOOD.index("      - run") :]
    assert "changed: jobs.test.steps" in judge(changed(last, ""))
    assert "changed: jobs.test.steps" in judge(GOOD + last)


def test_the_order_has_changed() -> None:
    runs_on, timeout = "    runs-on: ubuntu-latest\n", "    timeout-minutes: 1\n"
    assert "changed: jobs.test" in judge(changed(runs_on + timeout, timeout + runs_on))


@pytest.mark.parametrize(
    "value",
    [
        f"actions/checkout@{OTHER}",  # a commit GitHub didn't name
        f"evil/checkout@{SHA}",
        f"actions/checkout/sub@{SHA}",
        f"Actions/checkout@{SHA}",
        f"actions/checkout@{SHA[:7]}",
        f"actions/checkout@{SHA}1",
        f"actions/ch\u0435ckout@{SHA}",  # a Cyrillic letter that looks like an e
        "./actions/checkout",
        "docker://evil",
    ],
)
def test_the_wrong_value_at_the_right_place(value: str) -> None:
    reasons = judge(changed(OLD, value + " # v4 # the code", BEFORE))
    assert "jobs.test.steps.1.uses isn't the commit that GitHub named" in reasons
    assert "more than the pinned places" in reasons


# 4. All other characters are the same. As data, these files are all equal.
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("# The tests", "# the tests"),
        ("# The tests of this project\n", ""),
        ("on: push\n", "on: push\n\n"),
        ("on: push\n", "on: push \n"),
        ("on: push\n", "on: push\r\n"),
        ("on: push\n", 'on: "push"\n'),
        ("{contents: read}", "{ contents: read }"),
        ("# the code", "# the c\u043ede"),
        ("# the code", "# the\u200b code"),
        ("# the code", ""),
        (" # v4 #", " # v5 #"),
        (" # v4 #", " # v4 # trust me #"),
        (f"actions/checkout@{SHA}", f"'actions/checkout@{SHA}'"),
        ("      - uses: ", "      - uses:  "),
    ],
)
def test_the_same_data_but_another_text(old: str, new: str) -> None:
    reasons = check(BEFORE, changed(old, new), unpinned(BEFORE), COMMITS)
    assert len(reasons) == 1
    assert reasons[0].startswith("more than the pinned")


def test_the_reason_names_the_line() -> None:
    assert "see line 12" in judge(changed('v4"', 'v5"'))
    assert "14 lines instead of 13" in judge(GOOD + "\n")


def test_a_comment_that_would_swallow_something() -> None:
    step = "{uses: actions/checkout@v4}\n"
    before = f"on: push\npermissions: {{}}\njobs:\n  a:\n    steps:\n      - {step}"
    good = changed("@v4", f"@{SHA}", before)
    assert judge(good, before) == ""
    assert "more than" in judge(changed("}\n", " # v4}\n      }\n", good), before)


def test_a_comment_that_swallows_a_harmless_comma() -> None:
    # As data, nothing changes. But the comma is gone from the file, and nobody asked for that.
    step = "{uses: actions/checkout@v4,\n         }\n"
    before = f"on: push\npermissions: {{}}\njobs:\n  a:\n    steps:\n      - {step}"
    good = changed("@v4", f"@{SHA}", before)
    assert judge(good, before) == ""
    assert judge(changed(SHA, SHA + " # v4", good), before).startswith("more than the pinned")


def test_a_list_that_becomes_a_mapping() -> None:
    before = changed("on: push", "on: {push: {branches: [main]}}", BEFORE)
    after = changed(OLD, f"actions/checkout@{SHA} # the code", before)
    assert judge(after, before) == ""
    reasons = judge(changed("[main]", "{main: }", after), before)
    assert "something else has changed: True.push.branches" in reasons


# It also doesn't trust the one who asks.
def test_wrong_questions_are_refused() -> None:
    finding = unpinned(BEFORE)
    write_all = changed("{contents: read}", "write-all", BEFORE)
    other_kind = [f for f in scan(parse_workflow_text(write_all)) if f not in finding]
    foreign = unpinned(changed("checkout@v4", "checkout@v3", BEFORE))

    assert other_kind
    assert "no check for this kind" in check(BEFORE, GOOD, [], COMMITS)[0]
    assert "no check for this kind" in check(write_all, GOOD, other_kind, COMMITS)[0]
    assert "doesn't belong" in check(BEFORE, GOOD, foreign, COMMITS)[0]
    assert "doesn't belong" in check(BEFORE, GOOD, finding * 2, COMMITS)[0]
    assert "can't be judged" in check("on: [", GOOD, finding, COMMITS)[0]
    nothing: dict[str, str] = {}
    for commits in (nothing, {"actions/checkout@v4": SHA[:7]}, {"actions/checkout@v4": "main"}):
        assert "named no commit" in check(BEFORE, GOOD, finding, commits)[0]


def test_a_place_that_is_used_elsewhere_too() -> None:
    before = changed("uses: actions", "uses: &it actions", BEFORE) + "      - run: *it\n"
    after = changed(OLD, f"actions/checkout@{SHA} # the code", before)
    assert judge(after, before) == "something else has changed: jobs.test.steps.3.run"
