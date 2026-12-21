"""Unsafe artifact transfer: what the AI is asked, and how its answer gets into the file.

The AI names a new folder and writes the later scripts that use it. `artifact_check.py` decides.
"""

from typing import Any

from workflow_fixer.locate import newline_of, script_place, with_path_place
from workflow_fixer.models import Finding
from workflow_fixer.repair.ai_repair import (
    Kind,
    Skipped,
    Suggestion,
    Task,
    Wrong,
    fingerprint,
    line_of,
    read_json,
)
from workflow_fixer.repair.artifact_question import MAX_SCRIPTS, Download, question
from workflow_fixer.repair.artifact_use import FOLDER, later_scripts, old_folder, unclear_use
from workflow_fixer.repair.edit import Edit
from workflow_fixer.repair.script_edit import CannotWrite, new_script_edit
from workflow_fixer.repair.token_permissions import CHECKOUT
from workflow_fixer.rules.unsafe_artifact_transfer import RULE_ID

_SHAPE = '{"folder": ..., "scripts": [{"step": ..., "run": ...}]}'


def _mark(text: str, data: Any, finding: Finding) -> str:
    """The step, its action without the version, and today's folder. So pinning the action to a
    commit doesn't turn a no into a new question."""
    step = data["jobs"][finding.job_id]["steps"][(finding.step_index or 0) - 1]
    inputs = step.get("with")
    folder = str(inputs.get("path") or "") if isinstance(inputs, dict) else ""
    action = str(step["uses"]).partition("@")[0]
    return fingerprint("artifact", str(finding.job_id), str(finding.step_index), action, folder)


def _task(text: str, data: Any, finding: Finding) -> Task:
    job, number = finding.job_id or "", finding.step_index or 0
    if reason := unclear_use(data, job, number):
        raise Skipped(f"It isn't clear who uses the files: {reason}. Please repair it by hand")
    place = with_path_place(text, job, number)
    scripts = later_scripts(data, job, number)
    if sum(len(script) for script in scripts.values()) > MAX_SCRIPTS:
        raise Skipped(f"The scripts behind it are longer than {MAX_SCRIPTS} characters")
    places = {step: script_place(text, job, step) for step in scripts}
    steps = data["jobs"][job]["steps"]
    inputs = steps[number - 1]["with"]
    download = Download(
        action=str(steps[number - 1]["uses"]).partition("@")[0],
        artifact=str(inputs.get("name") or ""),
        folder=old_folder(inputs) or "",
        own_files=any(str(s.get("uses") or "").lower().startswith(CHECKOUT) for s in steps),
        scripts=scripts,
    )

    def read(answer: str) -> Suggestion:
        folder, new_scripts = _parse(answer, set(scripts))
        if scripts and not new_scripts:
            # Then something we can't see uses them, and would no longer find them.
            raise Skipped("The AI found no script that uses the files. Please repair it by hand")
        newline = newline_of(text)
        line = folder if place.value is not None else f"{place.indent}path: {folder}{newline}"
        edits = [Edit(place.start, place.end, line)]
        rewritten: list[str] = []
        for step, script in new_scripts.items():
            try:
                edits.append(new_script_edit(text, places[step], script))
            except CannotWrite as error:
                raise Wrong(f"step {step}: {error}") from None
            rewritten += [f"step {step}:", *_changed_lines(scripts[step], script)]
        removed = (f"path: {place.value}",) if place.value is not None else ()
        return Suggestion(
            tuple(edits),
            line_of(text, place.uses_start),
            (("path", folder),),
            removed,
            tuple(rewritten),
        )

    return Task(lambda earlier: question(download, earlier), read)


UNSAFE_ARTIFACT_TRANSFER = Kind(RULE_ID, _mark, _task)


def _parse(answer: str, known: set[int]) -> tuple[str, dict[int, str]]:
    wrong = Wrong(f"the answer isn't JSON of the shape {_SHAPE}")
    parsed = read_json(answer, _SHAPE)
    match parsed:
        case {"folder": str(folder), "scripts": list(entries)} if len(parsed) == 2:
            pass
        case _:
            raise wrong
    if not FOLDER.fullmatch(folder):
        raise Wrong("the folder isn't ${{ runner.temp }}/ and one simple name")
    scripts: dict[int, str] = {}
    for entry in entries:
        match entry:
            case {"step": int(step), "run": str(run)} if len(entry) == 2:
                pass
            case _:
                raise wrong
        if step not in known or step in scripts:
            raise Wrong(f"step {step} has no script behind the download, or is there twice")
        if len(run) > 2 * MAX_SCRIPTS:
            raise Wrong("a new script is much longer than the old one")
        scripts[step] = run
    return folder, scripts


def _changed_lines(old: str, new: str) -> list[str]:
    pairs = zip(old.splitlines(), new.splitlines(), strict=False)
    return [line for one, other in pairs if one != other for line in (f"- {one}", f"+ {other}")]
