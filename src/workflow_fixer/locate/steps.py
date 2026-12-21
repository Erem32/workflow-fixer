"""Where in the text are the `run` script, the `env` and the `path` input of one step?

The AI repairs change exactly these places. PyYAML knows where every value starts.
The rest is worked out here, and checked against what PyYAML read: if both don't agree, the place
isn't clear, and we say so instead of guessing.
"""

from dataclasses import dataclass

import yaml

from workflow_fixer.locate.places import CannotLocate, place_of_value, value_of

# Block scripts we can rewrite line by line. `|+` keeps the empty lines behind it, `>` folds lines.
_BLOCK_HEADERS = ("|", "|-")


@dataclass(frozen=True)
class Script:
    """The `run` value. `text[start:end]` is all that a new script replaces."""

    key_start: int  # where the word `run` starts
    start: int
    end: int
    value: str  # the script, as GitHub reads it
    style: str  # "|", "|-", "plain" or "'"
    indent: str  # for a block: the spaces in front of each line


@dataclass(frozen=True)
class Env:
    """Where new `NAME: value` lines go."""

    insert_at: int
    indent: str  # in front of each new line
    names: tuple[str, ...]  # the names already there
    exists: bool  # False: `env:` itself must be put in front of `run`, at the same column
    key_indent: str  # the spaces in front of the step's keys


def newline_of(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


@dataclass(frozen=True)
class WithPath:
    """The `path` input of an action. `text[start:end]` is its value. If there is none yet, both are
    the place for a new line behind the last input."""

    start: int
    end: int
    value: str | None  # None: there is no `path` yet
    indent: str  # in front of a new line
    uses_start: int  # where the word `uses` starts


def step_places(text: str, job_id: str, step_index: int) -> tuple[Script, Env]:
    """`text` must be a workflow our parser has already accepted. `step_index` counts from 1."""
    step = _step(text, job_id, step_index, ("run", "env"))
    run_key = next(key for key, _ in step.value if _is(key, "run"))
    script = _script(text, run_key, value_of(step, "run"))
    env_keys = [key for key, _ in step.value if _is(key, "env")]
    if not env_keys:
        column = " " * run_key.start_mark.column
        return script, Env(run_key.start_mark.index, column + "  ", (), False, column)
    return script, _env(text, value_of(step, "env"), " " * env_keys[0].start_mark.column)


def script_place(text: str, job_id: str, step_index: int) -> Script:
    """Only the script. The step's `env` may be written in any way."""
    step = _step(text, job_id, step_index, ("run",))
    value = value_of(step, "run")
    return _script(text, next(key for key, _ in step.value if _is(key, "run")), value)


def with_path_place(text: str, job_id: str, step_index: int) -> WithPath:
    """`path` below `with`, for a step that has `with`."""
    step = _step(text, job_id, step_index, ("uses", "with"))
    inputs = value_of(step, "with")
    insert_at, indent, names = _simple_lines(text, inputs, "with")
    uses = next((key.start_mark.index for key, _ in step.value if _is(key, "uses")), insert_at)
    if "path" not in names:
        return WithPath(insert_at, insert_at, None, indent, uses)
    assert isinstance(inputs, yaml.MappingNode)  # `_simple_lines` has made sure
    key, value = next(pair for pair in inputs.value if _is(pair[0], "path"))
    not_shared(text, key, value)
    place = place_of_value(text, value)
    return WithPath(place.start, place.end, place.value, indent, uses)


def _step(text: str, job_id: str, step_index: int, keys: tuple[str, ...]) -> yaml.MappingNode:
    """The step, if it and these keys are written in a way we can change."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    steps = value_of(value_of(value_of(root, "jobs"), job_id), "steps")
    if not isinstance(steps, yaml.SequenceNode) or not 1 <= step_index <= len(steps.value):
        raise CannotLocate("the list of steps can't be read")
    step = steps.value[step_index - 1]
    if not isinstance(step, yaml.MappingNode) or step.flow_style:
        raise CannotLocate("the step is written in an unusual way")
    for key, value in step.value:
        if any(_is(key, name) for name in keys):
            not_shared(text, key, value)
    return step


def not_shared(text: str, key: yaml.Node, value: yaml.Node) -> None:
    """`&name` lets other places use the same value with `*name`. A change would reach them too."""
    start = value.start_mark.index
    if start < key.end_mark.index or text.startswith(("&", "*"), start):
        raise CannotLocate(f"`{key.value}` is shared with another place")


def _is(node: yaml.Node, key: str) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.value == key


def _script(text: str, key: yaml.Node, node: yaml.Node) -> Script:
    if not isinstance(node, yaml.ScalarNode):
        raise CannotLocate("`run` isn't a text")
    start = node.start_mark.index
    if node.style == "|":
        return _block(text, key.start_mark.index, start, node.value)
    if node.style in (None, "'") and "\n" not in text[start : node.end_mark.index]:
        quoted = node.style == "'"
        inner_start, inner_end = start + quoted, node.end_mark.index - quoted
        written = text[inner_start:inner_end]
        if (written.replace("''", "'") if quoted else written) == node.value:
            style = "'" if quoted else "plain"
            return Script(key.start_mark.index, inner_start, inner_end, node.value, style, "")
    raise CannotLocate("`run` is written in an unusual way")


def _block(text: str, key_start: int, header_start: int, value: str) -> Script:
    line_end = text.find("\n", header_start)
    if line_end < 0:
        raise CannotLocate("`run` has no lines")
    header = text[header_start:line_end].rstrip("\r").split("#")[0].strip()
    if header not in _BLOCK_HEADERS:
        raise CannotLocate(f"`run: {header}` is written in an unusual way")
    start = line_end + 1
    lines = text[start:].splitlines(keepends=True)
    first = next((line for line in lines if line.strip()), "")
    indent = first[: len(first) - len(first.lstrip(" "))]
    if not indent:
        raise CannotLocate("`run` has no lines")
    taken, last_written = 0, 0
    for line in lines:
        if line.strip() and not line.startswith(indent):
            break
        taken += len(line)
        if line.strip():
            last_written = taken
    end = start + last_written
    read = "".join(_unindented(line, indent) for line in text[start:end].splitlines(keepends=True))
    read = read.rstrip("\n") + ("\n" if header == "|" else "")
    if read != value:
        raise CannotLocate("`run` is written in an unusual way")
    return Script(key_start, start, end, value, header, indent)


def _unindented(line: str, indent: str) -> str:
    """One line of a block, as YAML reads it: without the indent and with `\\n` as its end."""
    body = line.rstrip("\r\n")
    ending = "\n" if line != body else ""
    return body[len(indent) :] + ending if body.startswith(indent) else ending


def _env(text: str, node: yaml.Node, key_indent: str) -> Env:
    """New lines go behind the last one."""
    insert_at, indent, names = _simple_lines(text, node, "env")
    return Env(insert_at, indent, names, True, key_indent)


def _simple_lines(text: str, node: yaml.Node, what: str) -> tuple[int, str, tuple[str, ...]]:
    """Where a new line can go, its indent, and the names there. Only for simple `NAME: value`
    lines, one per line."""
    if not isinstance(node, yaml.MappingNode) or node.flow_style or not node.value:
        raise CannotLocate(f"`{what}` is written in an unusual way")
    for key, value in node.value:
        simple = isinstance(key, yaml.ScalarNode) and key.style is None
        one_line = isinstance(value, yaml.ScalarNode) and value.style in (None, "'", '"')
        if not (simple and one_line and key.start_mark.line == value.end_mark.line):
            raise CannotLocate(f"`{what}` is written in an unusual way")
    line_end = text.find("\n", node.value[-1][1].end_mark.index)
    if line_end < 0:
        raise CannotLocate(f"`{what}` is at the very end of the file")
    names = tuple(str(key.value) for key, _ in node.value)
    return line_end + 1, " " * node.value[0][0].start_mark.column, names
