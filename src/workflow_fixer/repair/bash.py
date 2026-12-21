"""The little of bash that a script-injection repair must know. It reads, it never runs anything.

- Which quotes a `${{ ... }}` stands in. In single quotes bash doesn't read `$NAME`, so moving the
  value into a variable would change what the script does. Those we don't repair.
- Which shell runs the step. Only bash: other shells read variables differently.
- Which names a new variable may have.
"""

import re
from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Any

from workflow_fixer.untrusted_input import Span


class Quotes(StrEnum):
    NONE = "none"
    DOUBLE = "double"
    SINGLE = "single"  # also $'...'


# A word starts after these. A `#` there starts a comment.
_WORD_BREAKS = frozenset(" \t\n;&|()<>")
# `<<WORD`, `<<-WORD`, `<<'WORD'`, but not the here-string `<<<`.
_HEREDOC = re.compile(r"<<-?[ \t]*['\"\\]?[A-Za-z_]")

NAME = re.compile(r"[A-Z][A-Z0-9_]{1,39}")
# Names that change how the shell or the tools in a job behave, and names GitHub sets itself.
_TAKEN = frozenset(
    {
        "PATH", "HOME", "IFS", "ENV", "SHELL", "SHELLOPTS", "CDPATH", "PWD", "OLDPWD", "USER",
        "LANG", "TERM", "TMPDIR", "PS1", "PS2", "PS4", "PROMPT_COMMAND", "HOSTNAME", "UID", "EUID",
        "PPID", "RANDOM", "SECONDS", "LINENO", "OPTARG", "OPTIND", "REPLY", "MAIL", "HISTFILE",
        "CI", "GOPATH", "GOFLAGS", "JAVA_HOME", "NO_PROXY",
    }
)  # fmt: skip
_TAKEN_STARTS = (
    "GITHUB_", "RUNNER_", "ACTIONS_", "INPUT_", "STATE_", "BASH", "LD_", "LC_", "GIT_", "NODE_",
    "NPM_", "PYTHON", "PERL", "RUBY", "JAVA_", "DOTNET_", "DOCKER_", "SSH_", "GPG_", "HTTP",
)  # fmt: skip


def quotes_at(script: str, spans: Sequence[Span]) -> list[Quotes]:
    """For each `${{ ... }}`: the quotes it stands in. Expressions themselves are skipped.

    GitHub replaces an expression before bash starts, so its own quotes are no bash quotes.
    """
    found: list[Quotes] = []
    state = Quotes.NONE
    comment = False
    position = 0
    for span in [*spans, None]:
        stop = span.start if span else len(script)
        while position < stop:
            char = script[position]
            if comment:
                comment = char != "\n"
            elif state is Quotes.SINGLE:
                if char == "\\" and _ansi(script, position):
                    position += 1
                elif char == "'":
                    state = Quotes.NONE
            elif state is Quotes.DOUBLE:
                if char == "\\":
                    position += 1
                elif char == '"':
                    state = Quotes.NONE
            elif char == "\\":
                position += 1
            elif char == "'":
                state = Quotes.SINGLE
            elif char == '"':
                state = Quotes.DOUBLE
            elif char == "#" and (position == 0 or script[position - 1] in _WORD_BREAKS):
                comment = True
            position += 1
        if span:
            found.append(Quotes.NONE if comment else state)
            position = span.end
    return found


def _ansi(script: str, position: int) -> bool:
    """Inside $'...' a backslash escapes, inside '...' it doesn't. Look back for the start."""
    start = script.rfind("'", 0, position)
    return start > 0 and script[start - 1] == "$"


def heredoc_before(script: str, position: int) -> bool:
    """Does a heredoc start before this place? Its lines follow other rules for quotes."""
    return _HEREDOC.search(script, 0, position) is not None


def name_problem(name: str) -> str | None:
    """Why a new variable can't have this name. None means it can."""
    if not NAME.fullmatch(name):
        return f"{name!r} isn't 2 to 40 capital letters, digits or _, starting with a letter"
    if name in _TAKEN or name.startswith(_TAKEN_STARTS):
        return f"{name} is used by the shell, GitHub or a common tool"
    return None


def used_in(script: str, name: str) -> bool:
    """Does the script already mention this name? Then a new variable would change its meaning."""
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", script) is not None


def shell_problem(document: Mapping[Any, Any], job_id: str, step_index: int) -> str | None:
    """Why this step's script isn't run by bash, or None if it is.

    The step's `shell`, else the job's and then the workflow's `defaults.run.shell`. Without any,
    GitHub uses bash on Linux and macOS runners, and PowerShell on Windows.
    """
    job = document["jobs"][job_id]
    step = job["steps"][step_index - 1]
    for where, shell in (
        ("the step", step.get("shell")),
        ("the job", _default_shell(job)),
        ("the workflow", _default_shell(document)),
    ):
        if shell is not None:
            return None if shell == "bash" else f"{where} uses the shell {shell!r}, not bash"
    runner = job.get("runs-on")
    if isinstance(runner, str) and runner.startswith(("ubuntu-", "macos-")):
        return None
    return "the runner isn't a plain Linux or macOS one, so the shell may not be bash"


def _default_shell(part: Mapping[Any, Any]) -> object:
    defaults = part.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    return run.get("shell") if isinstance(run, dict) else None
