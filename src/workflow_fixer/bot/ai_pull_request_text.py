"""The words of a pull request that an AI has written the repair for. One set of words per problem.

The same rules as in `pull_request_text.py`: text from a workflow or from the AI only appears as
code.
"""

from collections.abc import Callable
from dataclasses import dataclass

from workflow_fixer.bot.pull_request_text import MAX_LINES, MERGE_ADVICE, SKIP, code, name_for_title
from workflow_fixer.llm_client import settings
from workflow_fixer.repair import (
    ARTIFACT_CHECKS,
    PERMISSION_CHECKS,
    SCRIPT_CHECKS,
    WHAT_WRITE_DOES,
    AIRepair,
    Repaired,
)
from workflow_fixer.repair.ai_repair import TRIES
from workflow_fixer.rules import excessive_permissions, script_injection, unsafe_artifact_transfer


@dataclass(frozen=True)
class Words:
    title: Callable[[AIRepair], str]  # without the file's name
    commit: str
    wrong: str
    changed: str
    lines: Callable[[Repaired], list[str]]  # one repaired place, as code
    seen: str  # what the AI got to see
    checks: tuple[str, ...]
    look: tuple[str, ...]  # what a person should look at
    closing: str
    warning: Callable[[AIRepair], list[str]] = lambda repair: []  # more parts behind the change


def make_ai_title(problem: str, path: str, repair: AIRepair) -> str:
    return f"{WORDS[problem].title(repair)} in {name_for_title(path)}"


def make_commit_message(problem: str) -> str:
    return (
        f"{WORDS[problem].commit} {SKIP}\n\n"
        "An AI suggested it and plain code checked it. The pull request explains it."
    )


def make_ai_text(problem: str, path: str, file: str, repair: AIRepair) -> str:
    words = WORDS[problem]
    changed = [line for place in repair.places for line in words.lines(place)]
    tries = ", ".join(str(place.tries) for place in repair.places)
    parts = [
        "### What was wrong",
        words.wrong,
        code([path]),
        "### What has changed",
        words.changed,
        code(changed, MAX_LINES * 3),
        *words.warning(repair),
        "### Who wrote it, and what was checked",
        f"**An AI (Google Gemini, `{settings.MODEL}`) wrote this repair.** Plain code checked it, "
        f"no AI judged it. Nothing was run. {words.seen}",
        "\n".join(f"- {check}" for check in words.checks),
        f"Tries the AI needed, per place: {tries}. At most {TRIES} are allowed.",
        "### Please look at this yourself",
        "\n".join(f"- {point}" for point in (*words.look, MERGE_ADVICE)),
    ]
    if repair.problems:
        parts += ["### What stays as it is", code(repair.problems)]
    marks = sorted({place.mark for place in repair.places})
    parts += [
        f"Closing this without merging means no: {words.closing} If you change your mind, open it "
        "again.",
        f"<!-- workflow-fixer file={file} places={','.join(marks)} -->",
    ]
    return "\n\n".join(parts)


def _where(place: Repaired) -> str:
    where = "the whole file" if place.job is None else f"job {place.job}"
    return where if place.step is None else f"{where}, step {place.step}"


# Script injection


def _script_title(repair: AIRepair) -> str:
    if sum(len(place.added) for place in repair.places) == 1:
        return "Pass outside text to the script as a variable"
    return "Pass outside text to the scripts as variables"


def _script_lines(place: Repaired) -> list[str]:
    added = [f"+ {name}: {value}" for name, value in place.added]
    return [f"{_where(place)} (line {place.line}), new in env:", *added]


# Permissions


def _permission_lines(place: Repaired) -> list[str]:
    who = f"{_where(place)} (line {place.line}):"
    if place.job is None:
        who = f"the whole file (line {place.line}), for every job without its own permissions:"
    new = [f"+   {name}: {level}" for name, level in place.added]
    first = "+ permissions:" if new else "+ permissions: {}"
    return [who, *(f"- {line}" for line in place.removed), first, *new]


def _writes(repair: AIRepair) -> list[str]:
    """Every permission to write in a line of its own. Names and words are ours, not the AI's."""
    found = [
        f"- **`{name}: write`** lets {'the jobs' if place.job is None else 'the job'} "
        f"{WHAT_WRITE_DOES[name]}."
        for place in repair.places
        for name, level in place.added
        if level == "write"
    ]
    if not found:
        return ["**Nothing here allows writing.**"]
    return ["### It may still write this. Is it needed?", "\n".join(dict.fromkeys(found))]


# Artifacts


def _artifact_lines(place: Repaired) -> list[str]:
    new = [f"+ {name}: {value}" for name, value in place.added]
    return [
        f"{_where(place)} (line {place.line}), the download:",
        *(f"- {line}" for line in place.removed),
        *new,
        *place.rewritten,
    ]


_COMMENTS = (
    "**Comments on lines of their own have stayed.** They may describe how it was before. Please "
    "change them if they are no longer true."
)

WORDS = {
    script_injection.RULE_ID: Words(
        title=_script_title,
        commit="Pass outside text to scripts as variables",
        wrong="A script in this workflow contains text that an outsider can choose, such as an "
        "issue title or a branch name. GitHub pastes that text into the script before the shell "
        "starts, so it can run as commands, with the job's token and secrets.",
        changed="Each such value now comes in through an environment variable, and the script "
        "reads the variable. The shell reads a variable as data, never as commands. Nothing else "
        "in the script has changed.",
        lines=_script_lines,
        seen="The AI only saw the step it repaired.",
        checks=SCRIPT_CHECKS,
        look=(
            "**Does the script still do what you want?** The checks prove that only the values "
            "have moved, not that the script is right.",
        ),
        closing="the bot won't suggest a repair for these steps again, as long as their scripts "
        "stay the same.",
    ),
    excessive_permissions.RULE_ID: Words(
        title=lambda repair: "Give the workflow's token only what it needs",
        commit="Give the workflow's token only what it needs",
        wrong="Every job gets a token for this project. Whoever manages to run code in the job can "
        "use it. Here it may do everything, or the file doesn't say what it may do, so that a "
        "setting of the project decides.",
        changed="The file now names what the token may do. Everything that isn't named is "
        "forbidden. A comment directly behind `write-all` was about the old line, so it is gone.",
        lines=_permission_lines,
        warning=_writes,
        seen="The AI saw the actions, the scripts and the names of inputs and variables of the "
        "jobs, but no other values.",
        checks=PERMISSION_CHECKS,
        look=(
            "**Reading can't prove that these permissions are enough.** An action or a script can "
            "need more than anybody sees in this file. Then the job fails with "
            '"Resource not accessible by integration" or "403". Run the workflow once after '
            "merging, and add what is missing.",
            "**Is anything here more than before?** If nothing was set, a setting of the project "
            "decided until now. Then this can allow more reading than before, but no writing.",
            _COMMENTS,
        ),
        closing="the bot won't suggest permissions for this place again, as long as nobody "
        "changes them.",
    ),
    unsafe_artifact_transfer.RULE_ID: Words(
        title=lambda repair: "Unpack files from outside into a folder of their own",
        commit="Unpack files from outside into a folder of their own",
        wrong="This workflow downloads files that another run has made. That run can belong to a "
        "stranger's pull request. The files landed between the project's own files and could "
        "replace them, for example a script that runs next, with this workflow's token.",
        changed="The files now land in a folder of their own, and the scripts read them from "
        "there. So they can't replace anything of yours. No command has changed.",
        lines=_artifact_lines,
        seen="The AI only saw the download and the scripts behind it.",
        checks=ARTIFACT_CHECKS,
        look=(
            "**What is in the files still comes from a stranger.** This only stops them from "
            "replacing your files. If a script puts their content into a command, a comment or a "
            "web address, it should check it first, for example that a number is only digits.",
            "**Nobody can prove that every use of the files was found.** A script of yours can "
            "open one without its name standing here. Then it no longer finds the file. Run the "
            "workflow once after merging.",
            _COMMENTS,
        ),
        closing="the bot won't suggest a repair for this download again, as long as its step and "
        "its folder stay the same.",
    ),
}
