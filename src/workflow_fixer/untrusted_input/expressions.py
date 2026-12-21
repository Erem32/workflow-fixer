"""Find the `${{ ... }}` expressions in a piece of text and the untrusted names they read."""

import re
from dataclasses import dataclass

from workflow_fixer.untrusted_input.untrusted_names import is_untrusted

# `.*?` takes as little as possible, so two expressions on one line stay two.
# DOTALL lets `.` cross line ends, for an expression written over two lines.
_EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
# A fixed string such as 'main'. Inside one, GitHub writes a quote as ''.
_QUOTED = re.compile(r"'(?:[^']|'')*'")
# A list position such as [0]: read like GitHub's own `*`, "any one item".
_INDEX = re.compile(r"\[\s*\d+\s*\]")
# A dotted name such as github.event.pull_request.title or steps.my-step.outputs.x.
# The look-behind keeps the tail of a number (`e5` in `1e5`) or of
# `fromJSON(x).body` from counting as a name of its own.
_NAME = re.compile(r"(?<![\w.-])[A-Za-z_][\w-]*(?:\.(?:[\w-]+|\*))*")
_OPENING_BRACKET = re.compile(r"\s*\(")
_LITERALS = frozenset({"true", "false", "null"})


@dataclass(frozen=True)
class Expression:
    """One `${{ ... }}`: its text, and the values in it that an outsider can choose."""

    text: str  # what is between ${{ and }}, without the spaces around it
    untrusted_names: tuple[str, ...]  # empty when an outsider chooses none of its values

    @property
    def untrusted(self) -> bool:
        return bool(self.untrusted_names)


@dataclass(frozen=True)
class Span:
    """Where one `${{ ... }}` stands: `text[start:end]` is all of it, `inner` what is between."""

    start: int
    end: int
    inner: str  # without the spaces around it


def expression_spans(text: str) -> list[Span]:
    """Every `${{ ... }}` in `text` with its place, left to right."""
    # After the last `}}` nothing can be closed any more. Without this cut, a file full of `${{`
    # would be searched to its end again for each one, which takes minutes.
    closed = text[: text.rfind("}}") + 2] if "}}" in text else ""
    return [
        Span(match.start(), match.end(), match.group(1).strip())
        for match in _EXPRESSION.finditer(closed)
    ]


def find_expressions(text: str) -> list[Expression]:
    """Return every `${{ ... }}` in `text`, left to right."""
    expressions = []
    for span in expression_spans(text):
        untrusted = [name for name in names_in(span.inner) if is_untrusted(name)]
        # dict.fromkeys drops repeats and keeps the order: `a || a` lists `a` once.
        expressions.append(Expression(span.inner, tuple(dict.fromkeys(untrusted))))
    return expressions


def names_in(inner: str) -> list[str]:
    """Every name the expression reads.

    "Reads", not "passes on": `github.event.issue.title == 'bug'` gives only true or
    false, yet the title is still reported. That can cost a false alarm, never a miss.
    """
    # Quoted text is fixed by the workflow's author, so a name inside it is no value.
    code = _QUOTED.sub("''", inner)
    code = _INDEX.sub(".*", code)
    names = []
    for match in _NAME.finditer(code):
        name = match.group()
        if _OPENING_BRACKET.match(code, match.end()) or name.lower() in _LITERALS:
            continue  # a function such as format(...), or true / false / null
        names.append(name)
    return names
