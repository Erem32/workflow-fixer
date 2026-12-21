"""The shape of a reported security problem: Finding and its Severity.

Like everything in `models`, this imports nothing from the rest of the project
and does no I/O.
"""

from dataclasses import dataclass
from enum import StrEnum


class Severity(StrEnum):
    """How serious a finding is. A StrEnum, so it prints as plain text: "medium"."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass(frozen=True)
class Finding:
    """One possible security problem: which rule saw it, how serious, where, and why."""

    rule_id: str  # e.g. "unpinned-action"; stable, so results can be compared across runs
    severity: Severity
    message: str  # one sentence a person can act on
    job_id: str | None = None  # None when the problem is about the whole workflow
    step_index: int | None = None  # None when the problem is about the whole job
    notes: tuple[str, ...] = ()  # extra text for the reader, printed below the finding
