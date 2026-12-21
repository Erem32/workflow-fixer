"""Where in the text do the token's permissions stand, or where would they go?

Two shapes can be changed: `permissions: write-all` on one line, at the top or in a job, and a file
without any `permissions:` at the top. Everything else isn't clear, and we say so.
"""

import re
from dataclasses import dataclass

import yaml

from workflow_fixer.locate.places import CannotLocate, value_of
from workflow_fixer.locate.steps import not_shared

_VALUE = re.compile(r"""[ ]+(?:write-all|'write-all'|"write-all")""")
_REST = re.compile(r"[ \t]*(#[^\r\n]*)?(?=\r?\n|\Z)")


@dataclass(frozen=True)
class PermissionsPlace:
    """`text[start:end]` is all that a repair replaces: what stands behind `permissions:` up to the
    end of its line, or nothing, in front of `jobs:`."""

    start: int
    end: int
    exists: bool
    comment: str  # what stood behind `write-all`, with its `#`
    indent: str  # in front of each name
    key_start: int  # where the word `permissions` starts, or will start


def permissions_place(text: str, job_id: str | None) -> PermissionsPlace:
    """`text` must be a workflow our parser has already accepted. No job means the whole file."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    jobs = value_of(root, "jobs")
    part: yaml.Node | None = root
    outer = 0
    if job_id is not None:
        part = value_of(jobs, job_id)
        key = _key(jobs, job_id)
        not_shared(text, key, part)
        outer = key.start_mark.column
    if not isinstance(part, yaml.MappingNode) or part.flow_style:
        raise CannotLocate("the job or the file is written in an unusual way")
    if any(
        isinstance(key, yaml.ScalarNode) and key.value == "permissions" for key, _ in part.value
    ):
        return _existing(text, part, outer)
    if job_id is not None:
        raise CannotLocate("`permissions` isn't written directly there")
    return _missing(text, part, jobs)


def _existing(text: str, part: yaml.MappingNode, outer: int) -> PermissionsPlace:
    value_of(part, "permissions")  # refuses a name that is there twice
    key = _key(part, "permissions")
    start = key.end_mark.index + 1
    value = _VALUE.match(text, start)
    if key.style is not None or text[start - 1 : start] != ":" or value is None:
        raise CannotLocate("`permissions` is empty or written in an unusual way")
    rest = _REST.match(text, value.end())
    if rest is None:
        raise CannotLocate("`permissions` is written in an unusual way")
    column = key.start_mark.column
    indent = " " * (column + (column - outer or 2))
    comment = rest.group(1) or ""
    return PermissionsPlace(start, rest.end(), True, comment, indent, key.start_mark.index)


def _missing(text: str, root: yaml.MappingNode, jobs: yaml.Node) -> PermissionsPlace:
    """In front of `jobs:`, and of comments that stand directly above it: they belong to it."""
    key = _key(root, "jobs")
    if key.start_mark.column != 0 or not isinstance(jobs, yaml.MappingNode) or jobs.flow_style:
        raise CannotLocate("`jobs` is written in an unusual way")
    start = key.start_mark.index
    while start > 0:
        above = text.rfind("\n", 0, start - 1) + 1
        if not text.startswith("#", above):
            break
        start = above
    indent = " " * (jobs.value[0][0].start_mark.column or 2)
    return PermissionsPlace(start, start, False, "", indent, start)


def _key(node: yaml.Node | None, name: str) -> yaml.ScalarNode:
    if isinstance(node, yaml.MappingNode):
        for key, _ in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == name:
                return key
    raise CannotLocate(f"`{name}` can't be found")
