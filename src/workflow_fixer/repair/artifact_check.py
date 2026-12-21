"""Judges an artifact repair. It trusts neither the AI that wrote it nor our own code.

It only gets the two texts and the findings that should be gone. What may change:

- `path` of the download: a new folder below `${{ runner.temp }}`, away from the project's files.
- `run` of later steps in the same job: a file's name gets this folder in front of it.

It can't prove that every use of the files was found. The pull request says so.
"""

import copy
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import yaml

from workflow_fixer.locate import (
    CannotLocate,
    WithPath,
    newline_of,
    script_place,
    with_path_place,
)
from workflow_fixer.models import Finding
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.artifact_use import FOLDER, later_scripts, old_folder, unclear_use
from workflow_fixer.repair.bash import Quotes
from workflow_fixer.repair.bash_files import runs_it, spots
from workflow_fixer.repair.compare import (
    Allowed,
    differences,
    finding_reasons,
    new_script_at,
    only_these_places,
)
from workflow_fixer.rules.unsafe_artifact_transfer import RULE_ID

# What an empty list of reasons stands for, in words for the pull request.
ARTIFACT_CHECKS = (
    "The new file is still a readable workflow.",
    "The problem is gone, and there is no new one.",
    "The new folder is directly below `${{ runner.temp }}`, never in the project's own folder.",
    "Read as data, only `path` of the download and scripts behind it have changed.",
    "With the new folder taken out again, the scripts are the old ones, apart from quotes around "
    "the moved names. So no command was added, removed or changed.",
    "No script runs a moved file. They only read it, or hand its name to one of your own scripts.",
    "All other lines, also comments, are the same character by character.",
)

# A file's name as it stands in a script. `*` and `?` stand for several files.
_NAME = re.compile(r"(?:\./)?[A-Za-z0-9_*?][A-Za-z0-9_.*?-]*(?:/[A-Za-z0-9_*?][A-Za-z0-9_.*?-]*)*")
_BEFORE_NAME = frozenset(' \t\n"=<>@:(,')
_BEHIND_NAME = frozenset(' \t\n";|&)<>,:')


@dataclass(frozen=True)
class Move:
    """In the old script, a file's name at this place got the new folder."""

    at: int
    written: str  # as the old script writes it, for example `report.txt` or `reports/*.txt`


def check_artifacts(before: str, after: str, findings: Sequence[Finding]) -> list[str]:
    """The reasons against the repair. Empty means good."""
    if not findings or any(
        f.rule_id != RULE_ID or f.job_id is None or f.step_index is None for f in findings
    ):
        return ["there is no check for this kind of repair"]
    if len({finding.job_id for finding in findings}) != len(findings):
        return ["a job is named twice"]
    downloads = [(f.job_id or "", f.step_index or 0) for f in findings]
    try:
        old = scan(parse_workflow_text(before))
        old_data = yaml.safe_load(before)
        paths = [with_path_place(before, *where) for where in downloads]
    except (WorkflowParseError, CannotLocate) as error:
        return [f"the old file can't be judged: {error}"]
    if Counter(findings) - Counter(old):
        return ["a finding doesn't belong to the old file"]
    for where in downloads:
        if reason := unclear_use(old_data, *where):
            return [f"job {where[0]}: it isn't clear who uses the files: {reason}"]
    try:
        new = scan(parse_workflow_text(after))
        new_data = yaml.safe_load(after)
    except WorkflowParseError as error:
        return [f"the new file isn't a readable workflow: {error}"]

    reasons = list(finding_reasons(old, new, findings))
    if data_reasons := list(_data_reasons(old_data, new_data, downloads)):
        return reasons + data_reasons
    newline = newline_of(before)
    allowed: list[Allowed] = []
    try:
        for where, path in zip(downloads, paths, strict=True):
            job = where[0]
            old_scripts, new_scripts = (later_scripts(d, *where) for d in (old_data, new_data))
            step = old_data["jobs"][job]["steps"][where[1] - 1]
            folder = str(new_data["jobs"][job]["steps"][where[1] - 1]["with"]["path"])
            allowed.append(_new_path(path, folder, newline))
            for number in old_scripts:
                if old_scripts[number] != new_scripts[number]:
                    old_script = script_place(before, job, number)
                    new_script = script_place(after, job, number)
                    allowed.append(new_script_at(old_script, new_script, newline))
            named = FOLDER.fullmatch(folder)
            assert named is not None  # `_data_reasons` has made sure
            in_scripts = script_reasons(
                old_scripts, new_scripts, named.group(1), old_folder(step["with"]) or ""
            )
            reasons += [f"job {job}: {reason}" for reason in in_scripts]
    except CannotLocate as error:
        return [*reasons, f"the new file can't be judged: {error}"]
    return reasons + only_these_places(before, after, allowed, "the download and the scripts")


def _data_reasons(
    old_data: Any, new_data: Any, downloads: Sequence[tuple[str, int]]
) -> Iterator[str]:
    """Read as data: only these `path`s and scripts behind them have changed."""
    old_rest, new_rest = copy.deepcopy(old_data), copy.deepcopy(new_data)
    for job, number in downloads:
        try:
            old_steps, new_steps = (rest["jobs"][job]["steps"] for rest in (old_rest, new_rest))
            folder = new_steps[number - 1]["with"].pop("path", None)
            old_steps[number - 1]["with"].pop("path", None)
        except (KeyError, IndexError, TypeError, AttributeError):
            yield f"job {job}: the download can't be found any more"
            return
        if not isinstance(folder, str) or not FOLDER.fullmatch(folder):
            yield (
                f"job {job}: the folder must be ${{{{ runner.temp }}}}/ and one simple name, "
                f"not {folder!r}"
            )
        for steps in (old_steps, new_steps):
            for step in steps[number:]:
                if isinstance(step, dict) and isinstance(step.get("run"), str):
                    step["run"] = "a script"
    for path, _, _ in differences(old_rest, new_rest, ()):
        yield f"something else has changed: {'.'.join(path) or 'the whole file'}"


def _new_path(place: WithPath, folder: str, newline: str) -> Allowed:
    line = folder if place.value is not None else f"{place.indent}path: {folder}{newline}"

    def accept(after: str, at: int) -> int | None:
        return at + len(line) if after.startswith(line, at) else None

    return Allowed(place.start, place.end, accept)


def script_reasons(
    old: Mapping[int, str], new: Mapping[int, str], folder: str, old_place: str
) -> list[str]:
    """What is wrong with the new scripts. `folder` is the new folder's name, `old_place` what stood
    in front of the files before: nothing, or for example `reports/`."""
    moved: dict[int, tuple[Move, ...]] = {}
    for number in old:
        found = moves(old[number], new[number], folder, old_place)
        if found is None:
            return [f"step {number}: more than the files' folder has changed in the script"]
        moved[number] = found
        where = spots(old[number])
        for move in found:
            if reason := runs_it(old[number], where, move.at):
                return [f"step {number}: {move.written} can't be moved, {reason}"]
    if not old:
        return []
    names = {move.written for some in moved.values() for move in some}
    if not names:
        return ["no script uses the new folder, so it isn't clear who uses the files"]
    for number, script in old.items():
        if left := _left_behind(script, moved[number], names, old_place):
            return [f"step {number}: {left} is still used from the old folder"]
    return []


def moves(old: str, new: str, folder: str, old_place: str) -> tuple[Move, ...] | None:
    """Which names got the new folder? None if anything else is different.

    A moved name looks like this: `"$RUNNER_TEMP/report/a.txt"`, for several files
    `"$RUNNER_TEMP/report/"*.txt`, and inside quotes `$RUNNER_TEMP/report/a.txt`. We walk through
    both scripts at once. Sometimes a character fits in two ways, so we remember the other one.
    """
    where = spots(old)
    reference = rf"\$(?:RUNNER_TEMP|\{{RUNNER_TEMP\}})/{re.escape(folder)}/"
    whole = re.compile(rf'"{reference}([^"$`\\*?\s]+)"')
    in_front = re.compile(rf'"{reference}"')
    inside = re.compile(reference)

    def possible(i: int, j: int) -> Iterator[tuple[int, int, Move]]:
        """From here, a move ends at these places in the old and the new script."""
        if i >= len(old) or (i > 0 and old[i - 1] not in _BEFORE_NAME):
            return
        for start in {old_place, f"./{old_place}" if old_place else ""}:
            name = _NAME.match(old, i + len(start)) if old.startswith(start, i) else None
            if name is None or ".." in name.group():
                continue
            if name.end() < len(old) and old[name.end()] not in _BEHIND_NAME:
                continue
            move = Move(i, start + name.group())
            quotes = where[i].quotes
            if quotes is Quotes.NONE:
                if (match := whole.match(new, j)) and match.group(1) == name.group():
                    yield name.end(), match.end(), move
                if match := in_front.match(new, j):
                    yield name.start(), match.end(), move
            elif quotes is Quotes.DOUBLE and (match := inside.match(new, j)):
                yield name.start(), match.end(), move

    seen: set[tuple[int, int]] = set()
    waiting: list[tuple[int, int, tuple[Move, ...]]] = [(0, 0, ())]
    while waiting:
        i, j, done = waiting.pop()
        while (i, j) not in seen:
            seen.add((i, j))
            if i == len(old) and j == len(new):
                return done
            waiting += [(ni, nj, (*done, move)) for ni, nj, move in possible(i, j)]
            if i < len(old) and j < len(new) and old[i] == new[j]:
                i, j = i + 1, j + 1
            else:
                break
    return None


def _left_behind(script: str, moved: Sequence[Move], names: set[str], old_place: str) -> str | None:
    """A name that was moved in one place and not in another, or a use of the old folder."""
    where = spots(script)
    places = {move.at for move in moved}
    plain = {name.removeprefix("./") for name in names}
    for name in sorted(plain | ({old_place} if old_place else set())):
        behind = "" if name == old_place else r"(?![\w/-]|\.\w)"
        for match in re.finditer(rf"(?<![\w./-])(?:\./)?{re.escape(name)}{behind}", script):
            if match.start() not in places and not where[match.start()].comment:
                return name
    return None
