"""The one list of expression names whose value an outsider can choose.

Source: the list of untrusted input in GitHub's security hardening guide. GitHub's
current page (docs.github.com/en/actions/concepts/security/script-injections)
gives only the rule of thumb that such names typically end with `title`, `body`,
`ref`, `message`, `email`, `name`, `label`, `default_branch` or `page_name`. We
keep an exact list instead, because that suffix rule would also flag names only
the repository owner controls, such as `github.event.repository.name`.

The `workflow_run` names are the ones GitHub's code scanner CodeQL lists
(untrusted_event_properties.json, read December 2026).

To mark one more name as untrusted, add one line here (with who chooses it) and
a test. Nothing else changes.
"""

# `*` stands for any one item of a list, as in GitHub's own `commits.*.message`.
UNTRUSTED_NAMES = (
    "github.event.issue.title",  # anyone who opens an issue
    "github.event.issue.body",
    "github.event.pull_request.title",  # anyone who opens a pull request
    "github.event.pull_request.body",
    "github.event.comment.body",  # anyone who comments
    "github.event.review.body",  # anyone who reviews a pull request
    "github.event.pages.*.page_name",  # anyone who edits the wiki
    "github.event.commits.*.message",  # whoever wrote the pushed commits
    "github.event.head_commit.message",
    "github.event.head_commit.author.email",
    "github.event.head_commit.author.name",
    "github.event.commits.*.author.email",
    "github.event.commits.*.author.name",
    "github.event.pull_request.head.ref",  # the pull request's branch name
    "github.event.pull_request.head.label",
    "github.event.pull_request.head.repo.default_branch",  # set in the author's fork
    "github.head_ref",  # the pull request's branch name again, shorter
    # Under workflow_run: facts about the run that finished. If a pull request started it,
    # its author chose these.
    "github.event.workflow_run.head_branch",  # the pull request's branch name
    "github.event.workflow_run.pull_requests.*.head.ref",
    "github.event.workflow_run.display_title",  # usually the pull request's title
    "github.event.workflow_run.head_commit.message",  # whoever wrote the newest commit
    "github.event.workflow_run.head_commit.author.email",
    "github.event.workflow_run.head_commit.author.name",
    "github.event.workflow_run.head_commit.committer.email",
    "github.event.workflow_run.head_commit.committer.name",
    "github.event.workflow_run.head_repository.description",  # set in the author's fork
    "github.event.workflow_run.path",  # the workflow file's path; a pull request may add files
    "github.event.workflow_run.referenced_workflows.*.path",
)


def is_untrusted(name: str) -> bool:
    """True if an outsider can choose the value of `name`, or of something inside it.

    `github.event.pull_request` counts too: `toJSON(github.event.pull_request)`
    pastes the whole object, title included.
    """
    return any(matches(entry, name) for entry in UNTRUSTED_NAMES)


def matches(entry: str, name: str) -> bool:
    """True if `name` is the list entry, or an object that holds it."""
    # GitHub ignores case in names: `GitHub.Head_Ref` is `github.head_ref`.
    wanted, parts = entry.split("."), name.lower().split(".")
    # Same length: the name is the entry. Shorter: the name is an object that holds it.
    if len(parts) > len(wanted):
        return False
    # zip pairs the parts up and stops at the shorter list (strict=False allows that).
    return all(want == "*" or want == got for want, got in zip(wanted, parts, strict=False))
