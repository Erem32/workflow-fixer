"""Judges a script-injection repair. It trusts neither the AI that wrote it nor our own code.

It only gets the two texts and the findings that should be gone. A repair is good only if the list
of reasons against it is empty. What may change, for each repaired step and nothing else:

- `env` gets new lines. Each new value is exactly a `${{ ... }}` that stood in the old script.
- `run` gets a new script: the old one, where such values are replaced by their variable.
"""

import copy
import re
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import yaml

from workflow_fixer.locate import CannotLocate, Env, Script, newline_of, step_places
from workflow_fixer.models import Finding
from workflow_fixer.parser import WorkflowParseError, parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair.bash import Quotes, heredoc_before, name_problem, quotes_at, used_in
from workflow_fixer.repair.compare import (
    Allowed,
    differences,
    finding_reasons,
    new_script_at,
    only_these_places,
)
from workflow_fixer.rules.script_injection import RULE_ID
from workflow_fixer.untrusted_input import expression_spans

# What an empty list of reasons stands for, in words for the pull request.
SCRIPT_CHECKS = (
    "The new file is still a readable workflow.",
    "The problem is gone, and there is no new one.",
    "Read as data, only `env` and `run` of the repaired steps have changed, and `env` only got "
    "new names.",
    "Each new variable holds exactly a value that stood in the old script. So there is no new "
    "secret and no new value.",
    "All other lines, also comments, are the same character by character.",
    "With the old values put back in place of the new variables, the script is the old one again, "
    "apart from quotes around them. So no command was added, removed or changed.",
)

# A whole `${{ ... }}` and nothing else.
_ONE_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)


def _new_env(newline: str, with_key: bool) -> re.Pattern[str]:
    """What may be put into the text for new variables: only `NAME: value` lines, and `env:`
    itself if the step had none. With the file's own line ending."""
    end = re.escape(newline)
    lines = rf"(?:[ ]+[A-Z][A-Z0-9_]*:[ ][^\r\n#]*{end})+"
    return re.compile(rf"env:{end}{lines}[ ]*" if with_key else lines)


# A step: its job and number.
type _Where = tuple[str, int]


def check_scripts(before: str, after: str, findings: Sequence[Finding]) -> list[str]:
    """The reasons against the repair. Empty means good."""
    if not findings or any(
        f.rule_id != RULE_ID or f.job_id is None or f.step_index is None for f in findings
    ):
        return ["there is no check for this kind of repair"]
    steps = [(f.job_id or "", f.step_index or 0) for f in findings]
    if len(set(steps)) != len(steps):
        return ["a step is named twice"]
    try:
        old = scan(parse_workflow_text(before))
        old_data = yaml.safe_load(before)
        old_places = [step_places(before, *where) for where in steps]
    except (WorkflowParseError, CannotLocate) as error:
        return [f"the old file can't be judged: {error}"]
    if Counter(findings) - Counter(old):
        return ["a finding doesn't belong to the old file"]

    try:
        new = scan(parse_workflow_text(after))
        new_data = yaml.safe_load(after)
    except WorkflowParseError as error:
        return [f"the new file isn't a readable workflow: {error}"]
    reasons = list(finding_reasons(old, new, findings))
    data_reasons = list(_data_reasons(old_data, new_data, steps))
    if data_reasons:
        return reasons + data_reasons
    try:
        new_places = [step_places(after, *where) for where in steps]
    except CannotLocate as error:
        return [*reasons, f"the new file can't be judged: {error}"]
    reasons += _text_reasons(before, after, old_places, new_places)
    for where, (old_script, _), (new_script, _) in zip(steps, old_places, new_places, strict=True):
        added = _added_env(old_data, new_data, where)
        reasons += _script_reasons(old_script.value, new_script.value, added, where)
    return reasons


def _step(data: Any, where: _Where) -> Any:
    job, number = where
    return data["jobs"][job]["steps"][number - 1]


def _added_env(old_data: Any, new_data: Any, where: _Where) -> dict[str, str]:
    """The new variables of this step: name -> what stands between `${{` and `}}`."""
    old_env = _step(old_data, where).get("env") or {}
    added = list(_step(new_data, where)["env"].items())[len(old_env) :]
    return {name: _inner(value) or "" for name, value in added}


def _inner(value: object) -> str | None:
    match = _ONE_EXPRESSION.fullmatch(value) if isinstance(value, str) else None
    return match.group(1).strip() if match else None


def _data_reasons(old_data: Any, new_data: Any, steps: Sequence[_Where]) -> Iterator[str]:
    """Read as data: only `env` and `run` of these steps have changed, and `env` only got lines."""
    try:
        pairs = [(_step(old_data, where), _step(new_data, where)) for where in steps]
    except (KeyError, IndexError, TypeError):
        yield "a repaired step can't be found any more"
        return
    for where, (old_step, new_step) in zip(steps, pairs, strict=True):
        if not isinstance(new_step, dict) or not isinstance(new_step.get("run"), str):
            yield f"{_name(where)}: `run` is no longer a script"
            return
        old_keys = [key for key in old_step if key != "env"]
        if [key for key in new_step if key != "env"] != old_keys or (
            "env" in old_step and list(new_step) != list(old_step)
        ):
            yield f"{_name(where)}: its settings have changed"
            return
        yield from _env_reasons(old_data, old_step, new_step, where)

    # Everything else, read as data, must be exactly the same.
    old_rest, new_rest = copy.deepcopy(old_data), copy.deepcopy(new_data)
    for where in steps:
        for rest in (old_rest, new_rest):
            _step(rest, where).pop("env", None)
            _step(rest, where).pop("run", None)
    for path, _, _ in differences(old_rest, new_rest, ()):
        yield f"something else has changed: {'.'.join(path) or 'the whole file'}"


def _env_reasons(old_data: Any, old_step: Any, new_step: Any, where: _Where) -> Iterator[str]:
    old_env, new_env = old_step.get("env") or {}, new_step.get("env")
    if not isinstance(new_env, dict) or not isinstance(old_env, dict):
        yield f"{_name(where)}: `env` isn't a list of names and values"
        return
    kept = dict(list(new_env.items())[: len(old_env)])
    if list(differences(old_env, kept, ())):
        yield f"{_name(where)}: a variable that was there has changed"
    added = list(new_env.items())[len(old_env) :]
    if not added:
        yield f"{_name(where)}: no new variable"
    old_script = old_step.get("run") or ""
    in_script = {span.inner for span in expression_spans(old_script)}
    job = old_data["jobs"][where[0]]
    elsewhere = {*_names(job.get("env")), *_names(old_data.get("env"))}
    for name, value in added:
        problem = name_problem(str(name))
        if problem:
            yield f"{_name(where)}: {problem}"
        elif name in elsewhere:
            yield f"{_name(where)}: {name} is already a variable of the job or the workflow"
        elif used_in(old_script, name):
            yield f"{_name(where)}: the script already uses the name {name}"
        inner = _inner(value)
        if inner is None or inner not in in_script:
            yield f"{_name(where)}: the value of {name} didn't stand in the old script"


def _names(env: object) -> list[str]:
    return [str(name) for name in env] if isinstance(env, dict) else []


def _text_reasons(
    before: str,
    after: str,
    old_places: Sequence[tuple[Script, Env]],
    new_places: Sequence[tuple[Script, Env]],
) -> list[str]:
    """All other characters are the same. Where the new variables go, only `NAME: value` lines may
    have been put in. Where the script stands, the new script stands, as YAML reads it."""
    newline = newline_of(before)
    allowed: list[Allowed] = []
    for (old_script, env), (new_script, _) in zip(old_places, new_places, strict=True):
        allowed.append(Allowed(env.insert_at, env.insert_at, _new_lines(newline, env)))
        allowed.append(new_script_at(old_script, new_script, newline))
    return only_these_places(before, after, allowed, "the repaired steps")


def _new_lines(newline: str, env: Env) -> Callable[[str, int], int | None]:
    pattern = _new_env(newline, not env.exists)

    def accept(after: str, at: int) -> int | None:
        match = pattern.match(after, at)
        return match.end() if match else None

    return accept


def _script_reasons(old: str, new: str, added: dict[str, str], where: _Where) -> Iterator[str]:
    """With the old values put back for the new variables, the script must be the old one.

    For every `${{ ... }}` of the old script, the new one has either the same text, or a variable
    that holds exactly this value: `$NAME` or `${NAME}` inside double quotes, `"$NAME"` or
    `"${NAME}"` outside them. Between them, every character must be the same.
    """
    spans = expression_spans(old)
    quotes = quotes_at(old, spans)
    names_for: dict[str, list[str]] = {}
    for name, inner in added.items():
        names_for.setdefault(inner, []).append(name)
    used: set[str] = set()
    done, at = 0, 0
    for span, quote in zip(spans, quotes, strict=True):
        between = old[done : span.start]
        if not new.startswith(between, at):
            yield f"{_name(where)}: the script has changed, {_near(new, at)}"
            return
        at += len(between)
        done = span.end
        original = old[span.start : span.end]
        if new.startswith(original, at):
            at += len(original)
            continue
        if quote is Quotes.SINGLE:
            yield f"{_name(where)}: a value in single quotes can't become a variable"
            return
        if heredoc_before(old, span.start):
            yield f"{_name(where)}: a value inside a heredoc can't become a variable"
            return
        found = _reference(new, at, names_for.get(span.inner, []), quote)
        if found is None:
            yield f"{_name(where)}: the script has changed, {_near(new, at)}"
            return
        name, length = found
        used.add(name)
        at += length
    if new[at:] != old[done:]:
        yield f"{_name(where)}: the script has changed, {_near(new, at)}"
        return
    for name in added:
        if name not in used:
            yield f"{_name(where)}: the new variable {name} isn't used"


def _reference(new: str, at: int, names: Sequence[str], quote: Quotes) -> tuple[str, int] | None:
    """Which variable stands here, and how many characters it takes. None if none of `names`."""
    for name in names:
        forms = [f"${{{name}}}", f"${name}"]
        if quote is Quotes.NONE:
            forms = [f'"{form}"' for form in forms]
        for form in forms:
            if not new.startswith(form, at):
                continue
            after = new[at + len(form) : at + len(form) + 1]
            # `$TITLEx` would read the variable TITLEx. Behind a quote nothing can stick to it.
            if form.endswith(name) and (after.isalnum() or after == "_"):
                continue
            return name, len(form)
    return None


def _near(text: str, at: int) -> str:
    line = text.count("\n", 0, at) + 1
    return f"see line {line} of the script"


def _name(where: _Where) -> str:
    return f"job {where[0]}, step {where[1]}"
