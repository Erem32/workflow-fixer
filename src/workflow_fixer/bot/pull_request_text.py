"""The words of a pull request, and the one line in it that is for the bot itself.

File names and lines from the workflow can come from a stranger, and GitHub reads the text as
Markdown. So they only appear as plain code: no links, no pictures, no message to "@somebody".

The mark that keeps GitHub Actions from starting (`SKIP`) only belongs into the bot's own commit. If
the title or the text named it, GitHub could copy it into the commit that merges the pull request,
and the owner's checks on the main branch wouldn't run.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from workflow_fixer.repair import CHECKS, Change, Repair
from workflow_fixer.report import visible

SKIP = "[skip ci]"
COMMIT_MESSAGE = f"Pin actions to exact commits {SKIP}\n\nThe pull request explains it."
MERGE_ADVICE = (
    '**Merge it with "Create a merge commit".** The bot\'s commit has a mark that keeps '
    "GitHub Actions from starting before you have read this. With squash or rebase, the mark "
    "comes along, and your checks don't run on the main branch. When squashing, you can "
    "delete the mark, the words in square brackets, from the message."
)

MAX_LINES = 20
MAX_LINE = 200
# Every action the text stands for is in the bot's line. More than this, and it gets too long.
MAX_ACTIONS = 200

# A name outside of code: nothing in here means anything to Markdown or to GitHub.
_SIMPLE_NAME = re.compile(r"[A-Za-z0-9_-]{1,60}\.ya?ml")
# At the start of a line, where no text from a workflow can be: that always has four spaces first.
# Pinning names the actions, an AI repair the places. Each as a short number. `steps` is how the
# first AI pull requests said it.
_NOTE = re.compile(
    r"^<!-- workflow-fixer file=([0-9a-f]{40}) (?:actions|places|steps)="
    r"([0-9a-f]{16}(?:,[0-9a-f]{16})*) -->\s*$",
    re.MULTILINE,
)


@dataclass(frozen=True)
class Note:
    """What a pull request was about. `file` is Git's number for the content that was repaired.

    `marks` are the numbers of the actions it pinned, or of the places it repaired.
    """

    file: str
    marks: frozenset[str]


def number_of(action: str) -> str:
    """`actions/checkout@v4` as a short number, so no strange text gets into the bot's line."""
    return hashlib.sha256(action.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]


def read_note(text: str) -> Note | None:
    """None if somebody has removed or changed the line."""
    found = _NOTE.findall(text)
    return Note(found[-1][0], frozenset(found[-1][1].split(","))) if found else None


def name_for_title(path: str) -> str:
    name = path.rpartition("/")[2]
    return name if _SIMPLE_NAME.fullmatch(name) else "a workflow file"


def make_title(path: str, changes: Sequence[Change]) -> str:
    where = name_for_title(path)
    if len(changes) == 1:
        return f"Pin 1 action to its exact commit in {where}"
    return f"Pin {len(changes)} actions to their exact commits in {where}"


def make_text(path: str, file: str, repair: Repair) -> str:
    changes = repair.changes
    actions = sorted({number_of(change.before) for change in changes})
    changed = [
        line
        for change in changes
        for line in (f"line {change.line}:", f"- {change.before}", f"+ {change.after}")
    ]
    parts = [
        "### What was wrong",
        "This workflow uses code from other projects and names it by a tag or a branch. Its owner "
        "can let that name point to other code at any time, and the workflow would simply run it.",
        code([path]),
        "### What has changed",
        "Instead of the name, the exact commit stands there now. It is the one the name pointed "
        "to when this was written. Where the line has room, the old name stays as a comment.",
        code(changed, MAX_LINES * 3),
        "### What was checked",
        "By plain code. Nothing was run, and no AI was used.",
        "\n".join(f"- {check}" for check in CHECKS),
        "### Please look at this yourself",
        "- **Is this the version you want?** If somebody had already moved the tag to bad code, "
        "this would keep the bad code. Compare the commit with the project's releases.\n"
        "- **Updates no longer come by themselves.** A tool such as Dependabot can suggest them.\n"
        f"- {MERGE_ADVICE}",
    ]
    if repair.problems:
        parts += ["### What stays as it is", code(repair.problems)]
    parts += [
        "Closing this without merging means no: the bot won't suggest these actions for this file "
        "again. If you change your mind, open it again.",
        f"<!-- workflow-fixer file={file} actions={','.join(actions)} -->",
    ]
    return "\n\n".join(parts)


def code(lines: Sequence[str], most: int = MAX_LINES) -> str:
    """Four spaces mean code. Every entry is one line, so nothing can end it."""
    shown = [f"    {_short(line)}" for line in lines[:most]]
    if len(lines) > most:
        shown.append("    ... and more, see the changed file")
    return "\n".join(shown)


def _short(text: str) -> str:
    text = visible(text)
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 3] + "..."
