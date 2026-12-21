"""Where in the file is the `uses:` a finding talks about?

A finding only knows the job and the step. PyYAML also knows the position of every value. If the
place isn't completely clear, we say so instead of guessing.
"""

from dataclasses import dataclass

import yaml

from workflow_fixer.models import Finding


class CannotLocate(ValueError):
    """There is no single, simple place in the text. The message says why."""


@dataclass(frozen=True)
class Place:
    """A value in the text: `text[start:end] == value`, without any quotes."""

    start: int
    end: int
    value: str
    quoted: bool

    @property
    def after_quote(self) -> int:
        """The first position behind the value and its quote."""
        return self.end + self.quoted


def place_of_uses(text: str, finding: Finding) -> Place:
    """`text` must be a workflow that our parser has already accepted."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    job = value_of(value_of(root, "jobs"), finding.job_id or "")
    if finding.step_index is None:
        return place_of_value(text, value_of(job, "uses"))
    steps = value_of(job, "steps")
    if not isinstance(steps, yaml.SequenceNode) or finding.step_index > len(steps.value):
        raise CannotLocate("the list of steps can't be read")
    return place_of_value(text, value_of(steps.value[finding.step_index - 1], "uses"))


def value_of(node: yaml.Node | None, key: str) -> yaml.Node:
    if not isinstance(node, yaml.MappingNode):
        raise CannotLocate(f"`{key}` can't be found")
    found: list[yaml.Node] = [
        value
        for name, value in node.value
        if isinstance(name, yaml.ScalarNode) and name.value == key
    ]
    if len(found) > 1:
        raise CannotLocate(f"`{key}` is there twice")
    if not found:  # for example taken over from another part with `<<`
        raise CannotLocate(f"`{key}` isn't written directly there")
    return found[0]


def place_of_value(text: str, node: yaml.Node) -> Place:
    """Where a simple value on one line stands."""
    # Plain, or in quotes. Not a block (`|`, `>`), and not with escapes such as "\x41".
    if isinstance(node, yaml.ScalarNode) and node.style in (None, "'", '"'):
        quoted = node.style is not None
        end = node.end_mark.index - quoted
        start = end - len(node.value)
        if text[start:end] == node.value:
            return Place(start, end, node.value, quoted)
    raise CannotLocate("the value is written in an unusual way")
