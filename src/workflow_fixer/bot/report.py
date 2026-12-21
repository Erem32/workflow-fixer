"""Shows the result on GitHub: one check on the commit, with a note next to each problem's line.

The texts contain names from the workflow, and those can come from a stranger. GitHub reads the
check's summary as Markdown, where a name could become a link, a picture or a message to somebody.
So the summary only holds our own words, numbers, and errors as plain code.
"""

import asyncio
import json
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx2

from workflow_fixer.github_files import (
    API,
    MAX_LIST_BYTES,
    AccessRefused,
    Allowance,
    ask_github,
    read,
    send,
    unexpected_answer,
)
from workflow_fixer.locate import lines_of
from workflow_fixer.models import Finding, Severity, Workflow
from workflow_fixer.report import visible

CHECK_NAME = "workflow-fixer"

NOTES_PER_REQUEST = 50  # GitHub's limit
MAX_NOTES = 500  # ours: at most 10 requests for one commit
MAX_ERRORS = 20
MAX_TEXT = 2_000  # characters of one note or error. GitHub accepts 64 KB

_ORDER = {Severity.HIGH: 0, Severity.MEDIUM: 1, Severity.LOW: 2}
_LEVELS = {Severity.HIGH: "failure", Severity.MEDIUM: "warning", Severity.LOW: "notice"}

type Results = Sequence[tuple[Workflow, Sequence[Finding]]]


@dataclass(frozen=True)
class Check:
    conclusion: str  # GitHub's word for the mark: failure is red, success green, neutral grey
    title: str
    summary: str
    notes: list[dict[str, Any]]


def make_check(files: Mapping[str, str], results: Results, errors: Sequence[str]) -> Check:
    """`files` is path -> text, `results` and `errors` come from `pipeline.scan_files`."""
    found = [(workflow.path, finding) for workflow, findings in results for finding in findings]
    # The most serious first, because they stay if there are too many. Otherwise in their old order.
    shown = sorted(found, key=lambda entry: _ORDER[entry[1].severity])[:MAX_NOTES]
    if found:
        conclusion = "failure"
    elif errors or not results:
        conclusion = "neutral"  # not green: we can't say that everything is fine
    else:
        conclusion = "success"
    return Check(
        conclusion,
        _title(len(found), len(results), len(errors)),
        _summary(found, len(shown), len(results), errors),
        _notes(files, shown),
    )


def show_check(
    project: str,
    commit: str,
    check: Check,
    *,
    app_id: str,
    access: str,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> None:
    """Write the check. If an earlier attempt already did it, or a part of it, only add the rest."""
    address = f"{API}/repos/{project}/check-runs"
    earlier = _find(project, commit, app_id, access, transport)
    if earlier and earlier.finished:
        return
    number = earlier.number if earlier else None
    # The notes always have the same order, so the first ones are those already there.
    left = check.notes[earlier.notes if earlier else 0 :]
    while True:
        now, left = left[:NOTES_PER_REQUEST], left[NOTES_PER_REQUEST:]
        output = {"title": check.title, "summary": check.summary, "annotations": now}
        # The mark only appears with the last notes. So a check with a mark is always complete.
        state = (
            {"status": "in_progress"}
            if left
            else {"status": "completed", "conclusion": check.conclusion}
        )
        if number is None:
            new = {"name": CHECK_NAME, "head_sha": commit, **state, "output": output}
            number = _number(_send("POST", address, new, access, transport))
        else:
            _send("PATCH", f"{address}/{number}", {**state, "output": output}, access, transport)
        if not left:
            return


@dataclass(frozen=True)
class _Earlier:
    number: int
    finished: bool
    notes: int


def _find(
    project: str,
    commit: str,
    app_id: str,
    access: str,
    transport: httpx2.AsyncBaseTransport | None,
) -> _Earlier | None:
    """Our own check on this commit, if there is one."""
    address = (
        f"{API}/repos/{project}/commits/{commit}/check-runs"
        f"?check_name={CHECK_NAME}&app_id={app_id}&filter=all&per_page=100"
    )
    answer = asyncio.run(
        ask_github(
            lambda client: read(client, address, Allowance(MAX_LIST_BYTES)),
            transport,
            access=access,
        )
    )
    if answer is None:
        raise AccessRefused("GitHub doesn't show the checks of this commit.")
    try:
        found = [
            _Earlier(
                int(run["id"]),
                run["status"] == "completed",
                int(run["output"]["annotations_count"]),
            )
            for run in json.loads(answer)["check_runs"]
            # Another App may use the same name. GitHub filters too, but this must not go wrong.
            if run["name"] == CHECK_NAME and str(run["app"]["id"]) == app_id
        ]
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None
    return max(found, key=lambda run: (run.finished, run.notes), default=None)


def _send(
    method: str,
    address: str,
    data: Mapping[str, Any],
    access: str,
    transport: httpx2.AsyncBaseTransport | None,
) -> bytes:
    return asyncio.run(
        ask_github(
            lambda client: send(client, method, address, data),
            transport,
            access=access,
        )
    )


def _number(answer: bytes) -> int:
    try:
        return int(json.loads(answer)["id"])
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None


def _notes(files: Mapping[str, str], shown: Sequence[tuple[str, Finding]]) -> list[dict[str, Any]]:
    by_file: dict[str, list[Finding]] = {}
    for path, finding in shown:
        by_file.setdefault(path, []).append(finding)
    lines = {path: iter(lines_of(files[path], findings)) for path, findings in by_file.items()}
    notes = []
    for path, finding in shown:
        first, last = next(lines[path])
        notes.append(
            {
                "path": path,
                "start_line": first,
                "end_line": last,
                "annotation_level": _LEVELS[finding.severity],
                "title": f"{finding.rule_id} ({finding.severity})",
                "message": _short(finding.message),
            }
        )
    return notes


def _title(problems: int, checked: int, errors: int) -> str:
    if not checked:
        return "Nothing was checked"
    title = _count(problems, "problem") if problems else "No problems found"
    return title + (f", but {_count(errors, 'file')} can't be read" if errors else "")


def _summary(
    found: Sequence[tuple[str, Finding]], shown: int, checked: int, errors: Sequence[str]
) -> str:
    parts = [f"{_count(checked, 'workflow file')} checked with six rules. Nothing was run."]
    if found:
        kinds = Counter(finding.rule_id for _, finding in found)
        rows = [f"| `{rule}` | {count} |" for rule, count in kinds.most_common()]
        parts.append("\n".join(["| Problem | How often |", "|---|---|", *rows]))
    if shown < len(found):
        parts.append(
            f"**{len(found) - shown} more problems aren't shown next to their lines.** "
            f"The limit is {MAX_NOTES}, and the most serious ones come first."
        )
    if errors:
        # Four spaces mean code. One line each, so nothing can end it.
        lines = [f"    {_short(error)}" for error in errors[:MAX_ERRORS]]
        if len(errors) > MAX_ERRORS:
            lines.append(f"    ... and {len(errors) - MAX_ERRORS} more")
        parts.append("Not checked:\n\n" + "\n".join(lines))
    if not found:
        parts.append("This doesn't prove that the workflows are safe.")
    return "\n\n".join(parts)


def _short(text: str) -> str:
    text = visible(text)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def _count(number: int, word: str) -> str:
    return f"{number} {word}" + ("" if number == 1 else "s")
