import pytest

from workflow_fixer.untrusted_input import UNTRUSTED_NAMES, is_untrusted


@pytest.mark.parametrize("name", UNTRUSTED_NAMES)
def test_every_listed_name_is_untrusted(name: str) -> None:
    assert is_untrusted(name)


@pytest.mark.parametrize(
    "name",
    [
        "github.event.commits.*.message",  # `*` in the name matches `*` in the list
        "github.event.pages.*.page_name",
        "github.event.pull_request",  # an object that holds the title
        "github.event.workflow_run",  # an object that holds the branch name
        "github.event",  # holds everything the event carries
        "github",
        "GITHUB.HEAD_REF",  # GitHub ignores case
    ],
)
def test_names_an_outsider_can_choose(name: str) -> None:
    assert is_untrusted(name)


@pytest.mark.parametrize(
    "name",
    [
        "github.sha",  # chosen by GitHub
        "github.event.issue.number",
        "github.event.workflow_run.id",
        "github.event.workflow_run.conclusion",  # one word from a fixed list, such as success
        "github.event.workflow_run.event",
        "github.event.repository.name",  # ends in `name`, but only the owner chooses it
        "github.event.pull_request.title.extra",  # longer than any list entry
        "secrets.TOKEN",
        "env.TITLE",  # where an env value came from is not followed (yet)
    ],
)
def test_names_an_outsider_cannot_choose(name: str) -> None:
    assert not is_untrusted(name)
