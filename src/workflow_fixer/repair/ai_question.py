"""What every question for the AI shares. Together with the `*_question.py` files next to it, the
only place that decides what leaves this computer for Google.

No question names the project or the file, and none contains a secret. Text from a workflow stands
between two lines that it can't write itself. Before anything is sent, `secret_in` looks at it all.
"""

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

MAX_EARLIER_ANSWER = 4000

# Text that looks like a password, key or token. Such a question is never sent.
_SECRETS = re.compile(
    r"gh[pousr]_[A-Za-z0-9]{20,}"  # GitHub tokens
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|AIza[0-9A-Za-z_-]{30,}"  # Google keys
    r"|-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|xox[abposr]-[A-Za-z0-9-]{10,}"  # Slack
    r"|\bsk-[A-Za-z0-9_-]{20,}"  # OpenAI and others
    r"|\bAKIA[0-9A-Z]{16}\b"  # AWS
    r"|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}"  # signed tokens (JWT)
    r"|[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@"  # an address with a password
)


@dataclass(frozen=True)
class Earlier:
    """An earlier answer, and why our check refused it."""

    answer: str
    reasons: tuple[str, ...]


def secret_in(text: str) -> bool:
    return _SECRETS.search(text) is not None


def fence_tag(text: str) -> str:
    """The name of the fence around `text`. It depends on the text itself, so the text can't contain
    the end of its own fence: no text can know its own fingerprint and contain it.
    """
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]


def with_earlier(parts: Sequence[str], tag: str, earlier: Sequence[Earlier]) -> str:
    """The question's parts, then each refused answer with the reasons."""
    parts = list(parts)
    for number, try_ in enumerate(earlier, start=1):
        parts += [
            f"Your answer number {number} was refused by our checker. It stands between the "
            f"lines ANSWER-{tag} and END-ANSWER-{tag}.",
            f"ANSWER-{tag}\n{try_.answer[:MAX_EARLIER_ANSWER]}\nEND-ANSWER-{tag}",
            "The reasons:\n" + "\n".join(f"- {reason}" for reason in try_.reasons),
        ]
    if earlier:
        parts.append("Give a corrected answer that keeps every rule.")
    return "\n\n".join(parts)
