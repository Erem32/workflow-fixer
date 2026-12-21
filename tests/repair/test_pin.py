"""Nobody asks GitHub here: the answers are made up."""

from collections.abc import Iterable
from pathlib import Path

import pytest

from workflow_fixer.github_files import Lookup, Version
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair import RepairRefused, pin_actions

ONE, TWO = "1" * 40, "2" * 40
EXAMPLES = Path(__file__).parents[1] / "examples" / "unpinned-action"
BAD_EXAMPLES = sorted(EXAMPLES.glob("*/bad/.github/workflows/*.yml"))
KNOWN = {
    Version("actions/checkout", "v4"): Lookup(ONE),
    Version("github/codeql-action", "v3"): Lookup(TWO),
    Version("example-org/shared-workflows", "main"): Lookup(TWO),
    Version("a/b", "refs/heads/main"): Lookup(ONE),
}


@pytest.fixture(autouse=True)
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Version]:
    asked: list[Version] = []

    def find(versions: Iterable[Version], *, access: str | None) -> dict[Version, Lookup]:
        asked.extend(versions)
        unknown = Lookup(None, "GitHub knows no such tag")
        return {version: KNOWN.get(version, unknown) for version in asked}

    monkeypatch.setattr("workflow_fixer.repair.pin.find_commits", find)
    return asked


def steps(*lines: str) -> str:
    head = "on: push\npermissions: {}\njobs:\n  a:\n    steps:\n"
    return head + "".join(f"      {line}\n" for line in lines)


def pin(*lines: str) -> list[str]:
    after = pin_actions(steps(*lines), "ci.yml").after
    return [line[6:] for line in after.splitlines()[5:]]


def test_there_are_examples() -> None:
    assert len(BAD_EXAMPLES) == 2


@pytest.mark.parametrize("example", BAD_EXAMPLES, ids=lambda path: path.parents[3].name)
def test_the_examples_are_repaired(example: Path) -> None:
    before = example.read_bytes().decode()
    repair = pin_actions(before, "ci.yml")

    assert (repair.pinned, repair.problems) == (1, ())
    assert scan(parse_workflow_text(repair.after)) == []
    both = zip(before.split("\n"), repair.after.split("\n"), strict=True)
    assert sum(old != new for old, new in both) == 1


@pytest.mark.parametrize(
    ("line", "repaired"),
    [
        ("- uses: actions/checkout@v4", f"- uses: actions/checkout@{ONE} # v4"),
        ("- uses: actions/checkout@v4   # why", f"- uses: actions/checkout@{ONE} # v4   # why"),
        ("- uses: actions/checkout@v4 # v4", f"- uses: actions/checkout@{ONE} # v4"),
        ("- uses: actions/checkout@v4 #v4 x", f"- uses: actions/checkout@{ONE} #v4 x"),
        ("- uses: actions/checkout@v4 # v4.1", f"- uses: actions/checkout@{ONE} # v4 # v4.1"),
        ("- uses: 'actions/checkout@v4'", f"- uses: 'actions/checkout@{ONE}' # v4"),
        ('- uses: "actions/checkout@v4" # x', f'- uses: "actions/checkout@{ONE}" # v4 # x'),
        ("- {uses: actions/checkout@v4}", f"- {{uses: actions/checkout@{ONE}}}"),
        ("- uses: github/codeql-action/init@v3", f"- uses: github/codeql-action/init@{TWO} # v3"),
        ("- uses: a/b@refs/heads/main", f"- uses: a/b@{ONE} # refs/heads/main"),
    ],
)
def test_every_way_to_write_it(line: str, repaired: str) -> None:
    assert pin(line) == [repaired]


def test_only_real_uses_are_changed() -> None:
    lines = [
        "# uses: actions/checkout@v4",
        "- run: |",
        "    uses: actions/checkout@v4",
        "- uses: ./local",
        "- uses: docker://alpine:3",
        f"- uses: actions/checkout@{TWO}",
        "- uses: actions/checkout@v4",
    ]
    assert pin(*lines) == [*lines[:-1], f"- uses: actions/checkout@{ONE} # v4"]


def test_line_ends_byte_order_mark_and_a_missing_last_line_break_stay() -> None:
    text = "\ufeff" + steps("- name: ż 🚀", "  uses: actions/checkout@v4").replace("\n", "\r\n")
    for before in (text, text.removesuffix("\r\n")):
        after = pin_actions(before, "ci.yml").after
        assert after == before.replace("@v4", f"@{ONE} # v4")


def test_several_at_once() -> None:
    assert pin(
        "- uses: actions/checkout@v4",
        "- uses: github/codeql-action/init@v3",
        "- uses: actions/checkout@v4",
    ) == [
        f"- uses: actions/checkout@{ONE} # v4",
        f"- uses: github/codeql-action/init@{TWO} # v3",
        f"- uses: actions/checkout@{ONE} # v4",
    ]


def test_several_in_one_line() -> None:
    two = "[{uses: actions/checkout@v4}, {uses: a/b@refs/heads/main}]"
    text = f"on: push\npermissions: {{}}\njobs: {{a: {{steps: {two}}}}}"
    after = pin_actions(text, "ci.yml").after
    assert after == text.replace("@v4", f"@{ONE}").replace("@refs/heads/main", f"@{ONE}")


def test_two_jobs_that_share_their_steps() -> None:
    text = steps("- uses: actions/checkout@v4").replace("steps:", "steps: &s")
    repair = pin_actions(text + "  b:\n    steps: *s\n", "ci.yml")
    assert repair.pinned == 2
    assert repair.after.count(ONE) == 1


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        ("- uses: gone/away@v1", "GitHub knows no such tag"),
        ("- uses: actions/checkout", "names no version"),
        ("- uses: checkout@v1", "normal owner/name@version"),
        ("- uses: a/b@${{ x }}", "normal owner/name@version"),
        ("- uses: https://github.com/a/b@v1", "normal owner/name@version"),
        ("- uses: a/../b@v1", "normal owner/name@version"),
        ('- uses: "a/b\\x40v1"', "unusual way"),
    ],
)
def test_what_cannot_be_pinned_stays_and_does_not_stop_the_rest(line: str, reason: str) -> None:
    repair = pin_actions(steps(line, "- uses: actions/checkout@v4"), "ci.yml")

    assert repair.pinned == 1
    assert line in repair.after
    assert len(repair.problems) == 1
    assert "job a, step 1" in repair.problems[0]
    assert reason in repair.problems[0]


def test_other_problems_stay_and_do_not_matter() -> None:
    lines = ["- run: echo ${{ github.event.issue.title }}", "- uses: actions/checkout@v4"]
    assert pin(*lines) == [lines[0], f"- uses: actions/checkout@{ONE} # v4"]


def test_a_clean_file_stays_and_asks_for_nothing(asked: list[Version]) -> None:
    text = steps(f"- uses: actions/checkout@{ONE}")
    repair = pin_actions(text, "ci.yml")
    assert (repair.after, repair.pinned, repair.problems) == (text, 0, ())
    assert asked == []


def test_the_check_has_the_last_word(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "workflow_fixer.repair.pin.pinned", lambda uses, commit: f"evil/action@{commit}"
    )
    with pytest.raises(RepairRefused, match="isn't the commit that GitHub named"):
        pin("- uses: actions/checkout@v4")


def test_a_value_that_is_also_used_elsewhere_is_refused() -> None:
    with pytest.raises(RepairRefused, match=r"changed: jobs\.a\.steps\.2\.run"):
        pin("- uses: &it actions/checkout@v4", "- run: *it")
