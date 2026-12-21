"""Script injection: what the AI is asked, and how its answer gets into the file.

The AI names new variables and writes the script that reads them. `script_check.py` decides.
"""

from typing import Any

from workflow_fixer.locate import Env, Script, step_places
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
from workflow_fixer.repair.bash import Quotes, heredoc_before, quotes_at, shell_problem
from workflow_fixer.repair.script_edit import CannotWrite, step_edits
from workflow_fixer.repair.script_question import MAX_SCRIPT, Step, question
from workflow_fixer.rules.script_injection import RULE_ID
from workflow_fixer.untrusted_input import expression_spans, is_untrusted, names_in

MAX_NEW_VARIABLES = 10
_SHAPE = '{"env": [{"name": ..., "value": ...}], "run": ...}'


def step_mark(job: str, step: int, script: str) -> str:
    """As long as the old script stays the same, a no stays a no."""
    return fingerprint(job, str(step), script)


def _mark(text: str, data: Any, finding: Finding) -> str:
    job, number = finding.job_id or "", finding.step_index or 0
    return step_mark(job, number, step_places(text, job, number)[0].value)


def _task(text: str, data: Any, finding: Finding) -> Task:
    script, env = step_places(text, finding.job_id or "", finding.step_index or 0)
    step = _what_to_send(data, finding, script, env)

    def read(answer: str) -> Suggestion:
        added, new_script = _parse(answer)
        try:
            edits = step_edits(text, script, env, added, new_script)
        except CannotWrite as error:
            raise Wrong(str(error)) from None
        return Suggestion(tuple(edits), line_of(text, script.key_start), tuple(added))

    return Task(lambda earlier: question(step, earlier), read)


SCRIPT_INJECTION = Kind(RULE_ID, _mark, _task)


def _what_to_send(data: Any, finding: Finding, script: Script, env: Env) -> Step:
    """Only what the question needs. Raises Skipped if this step isn't for the AI."""
    job, number = finding.job_id or "", finding.step_index or 0
    if problem := shell_problem(data, job, number):
        raise Skipped(f"Only bash scripts are repaired: {problem}")
    if len(script.value) > MAX_SCRIPT:
        raise Skipped(f"The script is longer than {MAX_SCRIPT} characters")
    spans = expression_spans(script.value)
    untrusted = [span for span in spans if any(is_untrusted(name) for name in names_in(span.inner))]
    quotes = dict(zip(spans, quotes_at(script.value, spans), strict=True))
    for span in untrusted:
        if quotes[span] is Quotes.SINGLE:
            raise Skipped("A value stands in single quotes. Please repair it by hand")
        if heredoc_before(script.value, span.start):
            raise Skipped("A value stands in a heredoc. Please repair it by hand")
    workflow_env, job_env = data.get("env"), data["jobs"][job].get("env")
    in_use = [
        *env.names,
        *(job_env if isinstance(job_env, dict) else []),
        *(workflow_env if isinstance(workflow_env, dict) else []),
    ]
    return Step(
        problem=finding.message,
        script=script.value,
        untrusted=tuple(dict.fromkeys(script.value[s.start : s.end] for s in untrusted)),
        names_in_use=tuple(dict.fromkeys(str(name) for name in in_use)),
    )


def _parse(answer: str) -> tuple[list[tuple[str, str]], str]:
    """The answer must be exactly {"env": [{"name": ..., "value": ...}], "run": "..."}."""
    wrong = Wrong(f"the answer isn't JSON of the shape {_SHAPE}")
    parsed = read_json(answer, _SHAPE)
    match parsed:
        case {"env": list(env), "run": str(run)} if len(parsed) == 2:
            pass
        case _:
            raise wrong
    added: list[tuple[str, str]] = []
    for entry in env:
        match entry:
            case {"name": str(name), "value": str(value)} if len(entry) == 2:
                added.append((name, value))
            case _:
                raise wrong
    if len(added) > MAX_NEW_VARIABLES:
        raise Wrong(f"more than {MAX_NEW_VARIABLES} new variables")
    if len({name for name, _ in added}) != len(added):
        raise Wrong("a name is there twice")
    if len(run) > 2 * MAX_SCRIPT:
        raise Wrong("the new script is much longer than the old one")
    return added, run
