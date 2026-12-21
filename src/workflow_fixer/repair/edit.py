"""Changes single places in a text. Everything else stays the same, character by character."""

from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Edit:
    """Replace `text[start:end]` with `new`. If both are equal, `new` is only put in."""

    start: int
    end: int
    new: str


def apply(text: str, edits: Iterable[Edit]) -> str:
    parts: list[str] = []
    done = 0
    # The same edit twice is one edit: two jobs can share one list of steps.
    for edit in sorted(set(edits), key=lambda edit: (edit.start, edit.end)):
        if not done <= edit.start <= edit.end <= len(text):
            raise ValueError("these edits overlap or lie outside the text")
        parts += [text[done : edit.start], edit.new]
        done = edit.end
    return "".join([*parts, text[done:]])
