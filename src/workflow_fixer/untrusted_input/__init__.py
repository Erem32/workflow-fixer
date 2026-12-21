"""Finds `${{ ... }}` expressions in text and marks the values outsiders can choose.

Two questions, two lists: which text can an outsider write (`UNTRUSTED_NAMES`), and
which values select a pull request's code (`PULL_REQUEST_CODE_NAMES`)?

A shared helper, not a rule: several rules use it, so none of them has to import
another one.
"""

from workflow_fixer.untrusted_input.expressions import (
    Expression,
    Span,
    expression_spans,
    find_expressions,
    names_in,
)
from workflow_fixer.untrusted_input.pull_request_code import (
    PULL_REQUEST_CODE_NAMES,
    pull_request_code,
)
from workflow_fixer.untrusted_input.untrusted_names import UNTRUSTED_NAMES, is_untrusted

__all__ = [
    "PULL_REQUEST_CODE_NAMES",
    "UNTRUSTED_NAMES",
    "Expression",
    "Span",
    "expression_spans",
    "find_expressions",
    "is_untrusted",
    "names_in",
    "pull_request_code",
]
