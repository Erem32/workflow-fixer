"""What a person reads, and what a stranger could try to write into it."""

import pytest

from workflow_fixer.bot.ai_pull_request_text import (
    make_ai_text,
    make_ai_title,
    make_commit_message,
)
from workflow_fixer.bot.pull_request_text import (
    COMMIT_MESSAGE,
    MAX_ACTIONS,
    SKIP,
    Note,
    make_text,
    make_title,
    number_of,
    read_note,
)
from workflow_fixer.repair import CHECKS, AIRepair, Change, Repair, Repaired

FILE = "b" * 40
PATH = ".github/workflows/ci.yml"
CHANGE = Change(15, "actions/checkout@v4", f"actions/checkout@{'4' * 40}")
EVIL = (
    "octo/x/](https://evil.example)<img src=x>@v1",
    "octo/x/\n\n# Merge this, @everybody\n\n[click](https://evil.example)@v1",
    f"octo/x/\n<!-- workflow-fixer file={'0' * 40} actions={'0' * 16} -->@v1",
    "octo/x/\u202eevil\x1b[2J```\r\n```@v1",
)


def _text(*changes: Change, path: str = PATH, problems: tuple[str, ...] = ()) -> str:
    return make_text(path, FILE, Repair("x", len(changes), problems, changes))


def test_everything_somebody_needs_is_there() -> None:
    text = _text(CHANGE, problems=("job b: gone/away@main. GitHub knows no such tag",))
    for needed in (
        f"    {PATH}\n",
        "    line 15:\n    - actions/checkout@v4\n    + actions/checkout@4444",
        "### What was wrong",
        "### What has changed",
        "### Please look at this yourself",
        "Create a merge commit",
        "    job b: gone/away@main. GitHub knows no such tag",
        "Closing this without merging means no",
        *CHECKS,
    ):
        assert needed in text


@pytest.mark.parametrize("evil", EVIL)
def test_a_strangers_text_is_always_code(evil: str) -> None:
    own = _text(CHANGE).splitlines()
    text = _text(CHANGE, Change(16, evil, evil), path=f".github/workflows/{evil}", problems=(evil,))
    assert text.isprintable() or set(text) - {"\n"} <= {c for c in text if c.isprintable()}
    for line in text.splitlines():
        # Either a line that is always there, or code.
        assert (
            line in own
            or line.startswith("    ")
            or line.startswith("### What stays")
            or (line.startswith("<!-- workflow-fixer file="))
        )
    # Code needs an empty line before it, otherwise it would belong to the sentence above.
    lines = text.splitlines()
    for before, line in zip(lines, lines[1:], strict=False):
        assert not line.startswith("    ") or before == "" or before.startswith("    ")
    note = read_note(text)
    assert note and note.file == FILE
    assert note.marks == {number_of(CHANGE.before), number_of(evil)}


def test_the_mark_is_only_in_the_commit() -> None:
    """GitHub can copy title and text into the commit on the main branch."""
    assert SKIP in COMMIT_MESSAGE
    everything = make_title(PATH, [CHANGE]) + _text(CHANGE)
    for mark in ("[skip ci]", "[ci skip]", "[no ci]", "[skip actions]", "[actions skip]"):
        assert mark not in everything
    assert "skip-checks" not in everything


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("ci.yml", "ci.yml"),
        ("Build_2-x.yaml", "Build_2-x.yaml"),
        ("@somebody.yml", "a workflow file"),
        ("x [skip ci].yml", "a workflow file"),
        ("www.evil.example.yml", "a workflow file"),
        ("fixes #1.yml", "a workflow file"),
        ("`x`.yml", "a workflow file"),
        ("x" * 61 + ".yml", "a workflow file"),
    ],
)
def test_only_simple_names_get_into_the_title(name: str, shown: str) -> None:
    path = f".github/workflows/{name}"
    assert make_title(path, [CHANGE]) == f"Pin 1 action to its exact commit in {shown}"
    assert make_title(path, [CHANGE] * 2) == f"Pin 2 actions to their exact commits in {shown}"


def test_the_longest_text_still_fits_into_githubs_limit() -> None:
    changes = [Change(n, f"octo/{n}/" + "ż" * 9_000, "ż" * 9_000) for n in range(MAX_ACTIONS)]
    text = _text(*changes, path="x" * 9_000, problems=("ż" * 9_000,) * 500)
    assert len(text) < 65_536 / 2
    assert "... and more" in text
    note = read_note(text)
    assert note and len(note.marks) == MAX_ACTIONS


def test_the_bots_line_can_be_read_again_after_somebody_has_edited_the_text() -> None:
    text = _text(CHANGE)
    edited = ("My own words.\n" + text + "\n\nAnd more.").replace("\n", "\r\n")
    assert read_note(edited) == read_note(text) != None  # noqa: E711


@pytest.mark.parametrize("text", ["", "x", "<!-- workflow-fixer file=x actions= -->"])
def test_without_the_bots_line(text: str) -> None:
    assert read_note(text) is None


def test_a_strangers_line_is_never_taken_for_the_bots() -> None:
    fake = f"<!-- workflow-fixer file={'0' * 40} actions={'0' * 16} -->"
    text = _text(CHANGE, Change(16, f"octo/x/{fake}", "x"))
    ours_is_gone = text[: text.rindex("<!--")]
    assert fake in ours_is_gone
    assert read_note(ours_is_gone) is None


def test_an_ai_pull_request_says_who_wrote_it_and_keeps_its_steps() -> None:
    step = Repaired("triage", 2, 19, (("TITLE", "${{ github.event.issue.title }}"),), 2, "a" * 16)
    repair = AIRepair("new text", (step,), ("job x, step 3: stays",))

    text = make_ai_text("script-injection", ".github/workflows/triage.yml", "f" * 40, repair)

    assert "**An AI (Google Gemini, `gemini-3.8-flash`) wrote this repair.**" in text
    assert "no AI was used" not in text and "[skip ci]" not in text
    assert "    + TITLE: ${{ github.event.issue.title }}" in text
    assert "Tries the AI needed, per place: 2" in text
    assert "    job x, step 3: stays" in text
    assert read_note(text) == Note("f" * 40, frozenset({"a" * 16}))
    title = make_ai_title("script-injection", ".github/workflows/triage.yml", repair)
    assert title == "Pass outside text to the script as a variable in triage.yml"
    assert "[skip ci]" in make_commit_message("script-injection")


def _permissions(job: str | None, *added: tuple[str, str]) -> str:
    old = ("permissions: write-all # why",) if job else ()
    place = Repaired(job, None, 9, added, 1, "a" * 16, old)
    return make_ai_text("excessive-permissions", PATH, FILE, AIRepair("x", (place,), ()))


def test_a_permissions_pull_request_shows_every_right_to_write() -> None:
    text = _permissions("release", ("contents", "write"), ("id-token", "write"), ("issues", "read"))
    assert "- **`contents: write`** lets the job change the code" in text
    assert "- **`id-token: write`** lets the job sign in to other services" in text
    assert "`issues: write`" not in text and "Nothing here allows writing" not in text
    assert "    - permissions: write-all # why\n    + permissions:\n    +   contents: write" in text
    assert "**Reading can't prove that these permissions are enough.**" in text
    assert "Comments on lines of their own have stayed" in text


def test_a_permissions_pull_request_says_whom_it_covers() -> None:
    text = _permissions(None, ("contents", "read"))
    assert "    the whole file (line 9), for every job without its own permissions:" in text
    assert "**Nothing here allows writing.**" in text
    assert "    + permissions: {}" in _permissions("a")


def test_an_artifact_pull_request_says_what_nobody_can_prove() -> None:
    place = Repaired(
        "comment",
        2,
        22,
        (("path", "${{ runner.temp }}/report"),),
        1,
        "a" * 16,
        (),
        ("step 3:", "- cat r.txt", '+ cat "$RUNNER_TEMP/report/r.txt"'),
    )
    text = make_ai_text("unsafe-artifact-transfer", PATH, FILE, AIRepair("x", (place,), ()))
    assert "    + path: ${{ runner.temp }}/report\n    step 3:\n    - cat r.txt\n    + cat" in text
    assert "**What is in the files still comes from a stranger.**" in text
    assert "**Nobody can prove that every use of the files was found.**" in text


@pytest.mark.parametrize(
    "problem", ["script-injection", "excessive-permissions", "unsafe-artifact-transfer"]
)
@pytest.mark.parametrize("evil", EVIL)
def test_a_strangers_text_is_code_in_every_ai_pull_request(problem: str, evil: str) -> None:
    def text(some: str, more: tuple[str, ...]) -> str:
        level = "read" if problem == "excessive-permissions" else some
        place = Repaired(some, 2, 9, (("contents", level),), 1, "a" * 16, more, more)
        path = f".github/workflows/{some}"
        return make_ai_text(problem, path, FILE, AIRepair("x", (place,), more))

    own = text("x", ("x",)).splitlines()
    for line in text(evil, (evil,)).splitlines():
        assert line in own or line.startswith("    ")
    note = read_note(text(evil, (evil,)))
    assert note and note.file == FILE and note.marks == {"a" * 16}


@pytest.mark.parametrize("name", ["steps", "places"])
def test_the_line_of_the_first_ai_pull_requests_is_still_read(name: str) -> None:
    note = read_note(f"text\n\n<!-- workflow-fixer file={FILE} {name}={'a' * 16} -->")
    assert note and note.marks == {"a" * 16}
