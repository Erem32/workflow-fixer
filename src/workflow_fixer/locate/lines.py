"""Which lines of the file does a finding talk about? GitHub shows the problem next to them.

Unlike `places`, this never refuses: the lines are only shown, nothing is changed there. If the
exact place isn't clear, the answer is the start of the step, the job or the file.
"""

import re
from collections.abc import Callable, Iterable, Iterator

import yaml

from workflow_fixer.locate.places import CannotLocate, value_of
from workflow_fixer.models import Finding
from workflow_fixer.rules import (
    dangerous_pull_request_target,
    excessive_permissions,
    script_injection,
    secret_exposure,
)
from workflow_fixer.untrusted_input import Expression, find_expressions, pull_request_code

# From character, to character. The second one still belongs to it.
type Span = tuple[int, int]


def lines_of(text: str, findings: Iterable[Finding]) -> list[tuple[int, int]]:
    """First and last line for each finding, counted from 1.

    `text` must be a workflow that our parser has already accepted. All findings of one file come
    together, because reading a big file again for each of them would take minutes.
    """
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    return [_lines(text, root, finding) for finding in findings]


def _lines(text: str, root: yaml.Node | None, finding: Finding) -> tuple[int, int]:
    best = (0, 0)
    try:
        for span in _closer_and_closer(text, root, finding):
            best = span
    except CannotLocate:
        pass  # then the last place we were sure of
    # Counted as GitHub does it. YAML also sees a new line in some rare characters.
    first, last = (text.count("\n", 0, position) + 1 for position in best)
    return first, last


def _closer_and_closer(text: str, root: yaml.Node | None, finding: Finding) -> Iterator[Span]:
    """The job, then the step, then the exact place."""
    part = root
    if finding.job_id is not None:
        jobs = value_of(root, "jobs")
        yield _key(jobs, finding.job_id)
        part = value_of(jobs, finding.job_id)
    if finding.step_index is not None:
        steps = value_of(part, "steps")
        if not isinstance(steps, yaml.SequenceNode) or finding.step_index > len(steps.value):
            raise CannotLocate("the list of steps can't be read")
        part = steps.value[finding.step_index - 1]
        yield _start(part)

    match finding.rule_id:
        case excessive_permissions.RULE_ID:
            yield _permissions(part)
        case script_injection.RULE_ID:
            yield _key(part, "run")
            yield _expression(text, value_of(part, "run"), lambda found: found.untrusted)
        case secret_exposure.RULE_ID if finding.message.startswith(secret_exposure.WRITES):
            yield _key(part, "run")
            yield _search(text, value_of(part, "run"), secret_exposure.WRITES_FILE)
        case secret_exposure.RULE_ID:
            yield _json_secret(text, part)
        case dangerous_pull_request_target.RULE_ID:
            yield _pull_request_code(value_of(part, "with"))
        case _:  # the other two are about the action itself
            yield _whole(value_of(part, "uses"))


def _permissions(part: yaml.Node | None) -> Span:
    """`permissions:`, or else the first job that has none of its own."""
    try:
        return _key(part, "permissions")
    except CannotLocate:
        jobs = value_of(part, "jobs")
    for name, job in _entries(jobs):
        if not any(key.value == "permissions" for key, _ in _entries(job)):
            return _start(name)
    raise CannotLocate("every job has its own permissions")


def _json_secret(text: str, part: yaml.Node | None) -> Span:
    """The finding doesn't say where: it can be the script, or any value of `env:` or `with:`."""
    candidates: list[yaml.Node] = []
    for key, value in _entries(part):
        if key.value == "run":
            candidates.append(value)
        elif key.value in {"env", "with"}:
            candidates += [entry for _, entry in _entries(value)]
    for candidate in candidates:
        try:
            return _expression(text, candidate, secret_exposure.reads_json_secret)
        except CannotLocate:
            continue
    raise CannotLocate("the secret can't be found")


def _pull_request_code(inputs: yaml.Node) -> Span:
    for key, value in _entries(inputs):
        if (
            key.value in {"ref", "repository"}
            and isinstance(value, yaml.ScalarNode)
            and pull_request_code(value.value)
        ):
            return _whole(value)
    raise CannotLocate("the pull request's code can't be found")


def _expression(text: str, node: yaml.Node, wanted: Callable[[Expression], bool]) -> Span:
    """The first `${{ ... }}` of this kind. Searched as it is written, not as YAML reads it."""
    start, end = _written(text, node)
    for expression in find_expressions(text[start:end]):
        # find_expressions goes from left to right, and so do we.
        opening = text.index("${{", start, end)
        start = text.index("}}", opening, end) + 2
        if wanted(expression):
            return opening, start - 1
    raise CannotLocate("the expression is written in an unusual way")


def _search(text: str, node: yaml.Node, pattern: re.Pattern[str]) -> Span:
    match = pattern.search(text, *_written(text, node))
    if match is None:
        raise CannotLocate("the place is written in an unusual way")
    return match.start(), match.start()


def _written(text: str, node: yaml.Node) -> Span:
    """Where a value stands, without the line of `|` or `>`. Here the end doesn't belong to it."""
    start, end = node.start_mark.index, node.end_mark.index
    if isinstance(node, yaml.ScalarNode) and node.style in {"|", ">"}:
        start = text.index("\n", start, end) + 1 if "\n" in text[start:end] else end
    return start, end


def _entries(node: yaml.Node | None) -> list[tuple[yaml.ScalarNode, yaml.Node]]:
    if not isinstance(node, yaml.MappingNode):
        return []
    return [(key, value) for key, value in node.value if isinstance(key, yaml.ScalarNode)]


def _key(node: yaml.Node | None, name: str) -> Span:
    value_of(node, name)  # refuses a name that isn't there, or is there twice
    return _start(next(key for key, _ in _entries(node) if key.value == name))


def _start(node: yaml.Node) -> Span:
    return node.start_mark.index, node.start_mark.index


def _whole(node: yaml.Node) -> Span:
    """From the first to the last character of a simple value."""
    start, end = node.start_mark.index, node.end_mark.index
    if isinstance(node, yaml.ScalarNode) and node.style in {"|", ">"}:
        return start, start
    return start, max(start, end - 1)
