"""The one list of values that select a pull request's code, and the check against it.

This is a different question from `untrusted_names`. A commit SHA is harmless text: no
command fits in it, so it is not on that list. But `ref: <that SHA>` downloads whatever
the pull request's author wrote.

Source: GitHub's guide "Securely using pull_request_target", the values actions/checkout
itself refuses since v7 (its unsafe-pr-checkout-helper.ts), and for `workflow_run` also
the list of GitHub's code scanner CodeQL (UntrustedCheckoutQuery.qll).
"""

from workflow_fixer.untrusted_input.expressions import find_expressions, names_in
from workflow_fixer.untrusted_input.untrusted_names import matches

# `head` is the pull request's side, `base` the target repository's.
PULL_REQUEST_CODE_NAMES = (
    "github.event.pull_request.head.sha",  # the pull request's newest commit
    "github.event.pull_request.merge_commit_sha",  # that commit merged into the base branch
    "github.event.pull_request.head.ref",  # the pull request's branch name
    "github.head_ref",  # the branch name again, shorter
    "github.event.pull_request.head.repo.full_name",  # the fork, as owner/name
    "github.event.pull_request.head.repo.owner.login",  # the fork's owner, for <owner>/my-repo
    "github.event.pull_request.head.user.login",  # the fork's owner again
    # Under workflow_run: the same values, of the run that finished.
    "github.event.workflow_run.head_sha",  # the newest commit
    "github.event.workflow_run.head_commit.id",  # the newest commit again
    "github.event.workflow_run.pull_requests.*.head.sha",
    "github.event.workflow_run.head_branch",  # the branch name
    "github.event.workflow_run.pull_requests.*.head.ref",
    "github.event.workflow_run.head_repository.full_name",  # the fork, as owner/name
    "github.event.workflow_run.head_repository.owner.login",  # the fork's owner
)

# GitHub keeps every pull request's code at refs/pull/<number>/head and .../merge.
PULL_REQUEST_REFS = "refs/pull/"


def pull_request_code(text: str) -> list[str]:
    """Return what in `text` selects a pull request's code, each once. Empty if nothing does."""
    found = [
        name
        for expression in find_expressions(text)
        for name in names_in(expression.text)
        if any(matches(entry, name) for entry in PULL_REQUEST_CODE_NAMES)
    ]
    if PULL_REQUEST_REFS in text:
        found.append(PULL_REQUEST_REFS)
    return list(dict.fromkeys(found))
