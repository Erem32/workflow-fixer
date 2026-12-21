"""How does a bash script use its files? For the artifact repair. It reads, it never runs anything.

A file from a stranger may be read, but never run. So for each file name in a script we look at the
command in front of it: `cat report.txt` reads it, `bash report.txt` runs it. This knows only simple
scripts. Whatever it doesn't know is "unclear", and an unclear script isn't repaired.
"""

import re
from dataclasses import dataclass

from workflow_fixer.repair.bash import Quotes, heredoc_before
from workflow_fixer.untrusted_input import expression_spans


class Unclear(ValueError):
    """The script is written in a way that this can't read. The message says why."""


@dataclass(frozen=True)
class Spot:
    """What is known about one character of the script."""

    quotes: Quotes
    comment: bool
    command: int  # where the simple command begins that it belongs to
    outside: int | None  # where the `$(` around it stands


@dataclass
class _Level:
    quotes: Quotes
    command: int
    outside: int | None


# These only read the files they get, or show them.
_READS = frozenset(
    {
        "cat", "head", "tail", "grep", "wc", "cut", "sort", "uniq", "tr", "jq", "diff", "cmp", "ls",
        "stat", "file", "sha256sum", "echo", "printf", "read", "test", "[", "[[", "gh", "done",
    }
)  # fmt: skip
# Except behind one of these options.
_RUNS_WITH = {"jq": ("-f", "--from-file"), "sort": ("--compress-program",)}
_GH_READS = (["pr"], ["issue"], ["release"], ["api"])  # not `gh extension` or `gh alias`
# These run the file that comes first. Behind it, a file name is only an argument.
_RUNS_ITS_FIRST = frozenset({"bash", "sh", "python", "python3", "node", "ruby", "perl"})
# With one of these anywhere, a file's content could be run, or land next to our own files again.
_NEVER = frozenset(
    {
        "eval", "source", ".", "exec", "xargs", "parallel", "sudo", "env", "command", "builtin",
        "alias", "trap", "timeout", "nohup", "ssh", "tee", "cp", "mv", "ln", "install", "rsync",
        "tar", "unzip", "zsh", "dash", "ksh", "pwsh", "cd", "pushd", "find", "make", "awk", "sed",
    }
)  # fmt: skip
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "\\"})

_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*\+?=")
# Never with a `-` in front: `bash -c` is an option, not a file.
_OWN_PATH = re.compile(r"(?:\./)?\w[\w.-]*(?:/\w[\w.-]*)*")
_PARAMETER = re.compile(r"\$\{[^{}\"'`$]*\}")
_ENDS_COMMAND = re.compile(r"[;\n|&)]")
# Except to nowhere and to the summary of the run, which is only shown.
_WRITES_FILE = re.compile(
    r">(?![&>(])[ \t]*+(?!/dev/null(?![\w/.])|\"?\$\{?GITHUB_STEP_SUMMARY\}?\"?(?![\w/.]))"
)
# What a later step reads from these is run, or pasted into its script.
_FOR_LATER_STEPS = re.compile(r"GITHUB_(?:ENV|PATH|OUTPUT|STATE)\b")
_TEMPORARY = re.compile(r"RUNNER_TEMP|runner\.temp|/tmp\b", re.IGNORECASE)


def spots(script: str) -> list[Spot]:
    """One entry for each character. Raises Unclear."""
    expressions = {span.start: span.end for span in expression_spans(script)}
    found: list[Spot] = []
    levels = [_Level(Quotes.NONE, 0, None)]

    def put(end: int, quotes: Quotes | None = None, comment: bool = False) -> None:
        level = levels[-1]
        spot = Spot(quotes or level.quotes, comment, level.command, level.outside)
        found.extend([spot] * (min(end, len(script)) - len(found)))

    while (at := len(found)) < len(script):
        level, char = levels[-1], script[at]
        parameter = _PARAMETER.match(script, at)
        if at in expressions:  # GitHub replaces it before bash starts
            put(expressions[at])
        elif parameter:
            put(parameter.end())
        elif char == "\\":
            put(at + 2)
        elif char == "`":
            raise Unclear("a script uses `...`")
        elif script.startswith("$(", at):
            put(at + 2)
            levels.append(_Level(Quotes.NONE, at + 2, at))
        elif level.quotes is Quotes.DOUBLE:
            put(at + 1)
            if char == '"':
                levels.pop()
        elif char == '"':
            put(at + 1)
            levels.append(_Level(Quotes.DOUBLE, level.command, level.outside))
        elif char == "'":
            if script[at - 1 : at] == "$":
                raise Unclear("a script uses $'...'")
            put(_single_end(script, at, expressions), Quotes.SINGLE)
        elif char == "#" and (at == 0 or script[at - 1] in " \t\n;&|()"):
            end = script.find("\n", at)
            put(end if end >= 0 else len(script), comment=True)
        elif char == "(":
            put(at + 1)
            levels.append(_Level(Quotes.NONE, at + 1, None))
        elif char == ")":
            if len(levels) == 1:
                raise Unclear("the brackets of a script can't be read")
            put(at + 1)
            levels.pop()
        else:
            put(at + 1)
            # `2>&1` and `&> file` don't end the command.
            joined = char == "&" and ">" in script[max(at - 1, 0) : at + 2]
            if char in ";\n|&" and not joined:
                level.command = at + 1
    if len(levels) != 1:
        raise Unclear("the quotes or brackets of a script can't be read")
    return found


def _single_end(script: str, start: int, expressions: dict[int, int]) -> int:
    at = start + 1
    while at < len(script):
        if at in expressions:
            at = expressions[at]
        elif script[at] == "'":
            return at + 1
        else:
            at += 1
    raise Unclear("the quotes of a script can't be read")


def unclear(script: str) -> str | None:
    """Why nobody can say what this script does with the files. None means that it is clear."""
    if heredoc_before(script, len(script)):
        return "a script has a heredoc"
    if _TEMPORARY.search(script):
        return "a script already uses a folder for temporary files"
    if _FOR_LATER_STEPS.search(script):
        return "a script hands values to later steps"
    try:
        found = spots(script)
    except Unclear as error:
        return str(error)
    for match in _WRITES_FILE.finditer(script):
        spot = found[match.start()]
        if spot.quotes is Quotes.NONE and not spot.comment:
            return "a script writes a file"
    for start in sorted({spot.command for spot in found if not spot.comment}):
        end = _ENDS_COMMAND.search(script, start)
        words = _words(script[start : end.start() if end else len(script)])
        if not words:
            continue
        first = words[0].strip("\"'")
        if first in _NEVER:
            return f"a script uses `{first}`"
        if first in _RUNS_ITS_FIRST and not _has_own_script(words):
            return f"it isn't clear what `{first}` runs"
        if first.startswith("$"):
            return "a script runs what a variable says"
    return None


def runs_it(script: str, found: list[Spot], at: int) -> str | None:
    """Why the file whose name starts at `at` may be run instead of read. None: it is only read."""
    spot = found[at]
    if spot.comment:
        return "its name stands in a comment"
    front = script[spot.command : at].rstrip('"')
    words = _words(front)
    if not words:
        if front.strip().endswith("="):
            return "its name goes into a variable"
        return "it is run as a command"
    if reason := _reason(words):
        return reason
    # `$(cat file)`: what happens with the content?
    outside = spot.outside
    while outside is not None:
        outer = found[outside]
        front = script[outer.command : outside].rstrip('"')
        words = _words(front)
        if not words and not front.strip().endswith("="):
            return "its content is run as a command"
        if words and (reason := _reason(words)):
            return f"its content goes to a command: {reason}"
        outside = outer.outside
    return None


def _reason(words: list[str]) -> str | None:
    command = words[0]
    if command in _RUNS_ITS_FIRST:
        return None if _has_own_script(words) else f"`{command}` runs it"
    if any(words[-1].split("=")[0] == option for option in _RUNS_WITH.get(command, ())):
        return f"`{command}` runs it"
    if command == "gh" and words[1:2] not in _GH_READS:
        return "`gh` may do more with it than read it"
    if command in _READS or ("/" in command and _OWN_PATH.fullmatch(command)):
        return None
    return f"`{command}` may do more with it than read it"


def _has_own_script(words: list[str]) -> bool:
    """`bash scripts/comment.sh ...`: a file of our own comes first, no option."""
    return len(words) > 1 and _OWN_PATH.fullmatch(words[1]) is not None


def _words(text: str) -> list[str]:
    """The words of one command, without `if`, `then`, `NAME=value` and the like in front."""
    words = text.split()
    while words and (words[0] in _KEYWORDS or _ASSIGNMENT.match(words[0])):
        words.pop(0)
    return words
