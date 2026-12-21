import hashlib
import hmac
import json
import logging
from typing import Any

import pytest

from workflow_fixer.bot.messages import (
    BotSettings,
    Ignored,
    Push,
    Unreadable,
    ai_repairs,
    bot_settings,
    read_push,
    signature_fits,
)

COMMIT = "1234567890abcdef1234567890abcdef12345678"
PROJECTS = frozenset({"octo/app"})

# From GitHub's documentation, "Validating webhook deliveries", "Testing the webhook payload
# validation".
GITHUBS_SECRET = "It's a Secret to Everybody"
GITHUBS_MESSAGE = b"Hello, World!"
GITHUBS_SIGNATURE = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"


def _message(**changes: Any) -> bytes:
    repository = {"full_name": "octo/app", "default_branch": "main"}
    message = {"ref": "refs/heads/main", "after": COMMIT, "deleted": False}
    return json.dumps(message | {"repository": repository} | changes).encode()


def test_githubs_own_example_fits() -> None:
    assert signature_fits(GITHUBS_SECRET, GITHUBS_MESSAGE, GITHUBS_SIGNATURE)


@pytest.mark.parametrize(
    "signature",
    [
        None,
        "",
        "sha256=",
        GITHUBS_SIGNATURE.removeprefix("sha256="),
        GITHUBS_SIGNATURE.replace("sha256", "sha1"),
        GITHUBS_SIGNATURE[:-1],
        GITHUBS_SIGNATURE[:-1] + "8",
        GITHUBS_SIGNATURE + "0",
        "sha256=é",
        "\x00",
    ],
)
def test_any_other_signature_is_refused(signature: str | None) -> None:
    assert not signature_fits(GITHUBS_SECRET, GITHUBS_MESSAGE, signature)


def test_another_message_or_secret_is_refused() -> None:
    assert not signature_fits(GITHUBS_SECRET, GITHUBS_MESSAGE + b" ", GITHUBS_SIGNATURE)
    assert not signature_fits(GITHUBS_SECRET + "x", GITHUBS_MESSAGE, GITHUBS_SIGNATURE)


def test_a_signature_made_with_an_empty_secret_is_refused() -> None:
    signature = "sha256=" + hmac.new(b"", GITHUBS_MESSAGE, hashlib.sha256).hexdigest()
    assert not signature_fits("", GITHUBS_MESSAGE, signature)


def test_a_push_to_the_default_branch_is_read() -> None:
    assert read_push("push", _message(), PROJECTS) == Push("octo/app", COMMIT)


def test_upper_and_lower_case_is_the_same_project() -> None:
    repository = {"full_name": "Octo/App", "default_branch": "main"}
    push = read_push("push", _message(repository=repository), PROJECTS)
    assert push == Push("octo/app", COMMIT)


@pytest.mark.parametrize(
    "changes",
    [
        {"ref": "refs/heads/other"},
        {"ref": "refs/heads/feature/main"},
        {"ref": "refs/heads/Main"},
        {"ref": "refs/tags/v1"},
        {"ref": "refs/tags/main"},
        {"ref": "main"},
        {"after": "0" * 40, "deleted": True},
        {"ref": "refs/heads/old", "after": "0" * 40, "deleted": True},
        {"repository": {"full_name": "octo/other", "default_branch": "main"}},
        {"repository": {"full_name": "octo/app/x", "default_branch": "main"}},
        {"repository": {"full_name": "", "default_branch": "main"}},
    ],
)
def test_other_pushes_are_ignored(changes: dict[str, Any]) -> None:
    with pytest.raises(Ignored):
        read_push("push", _message(**changes), PROJECTS)


def test_the_default_branch_is_the_one_github_names() -> None:
    repository = {"full_name": "octo/app", "default_branch": "release/2"}
    message = _message(ref="refs/heads/release/2", repository=repository)
    assert read_push("push", message, PROJECTS).commit == COMMIT
    with pytest.raises(Ignored):
        read_push("push", _message(repository=repository), PROJECTS)


@pytest.mark.parametrize("event", ["ping", "pull_request", "Push", "", None])
def test_other_events_are_ignored_whatever_they_contain(event: str | None) -> None:
    for body in (_message(), b'{"zen": "Design for failure."}', b"not JSON"):
        with pytest.raises(Ignored):
            read_push(event, body, PROJECTS)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not JSON",
        b"payload=%7B%7D",  # what GitHub sends with the other content type
        b"\xff\xfe\xfa",
        b"[" * 100_000,
        b"9" * 10_000,
        b"null",
        b"[]",
        b"{}",
        _message(ref=None),
        _message(ref=["refs/heads/main"]),
        _message(after=None),
        _message(after=12),
        _message(after="abc"),
        _message(after=COMMIT + "\n"),
        _message(after=COMMIT.upper()),
        _message(repository=None),
        _message(repository="octo/app"),
        _message(repository={"full_name": "octo/app"}),
        _message(repository={"full_name": ["octo/app"], "default_branch": "main"}),
        _message(repository={"full_name": "octo/app", "default_branch": None}),
    ],
    ids=range(21),
)
def test_unexpected_content_is_an_error_we_know(body: bytes) -> None:
    with pytest.raises(Unreadable):
        read_push("push", body, PROJECTS)


def _variables(**changes: str) -> dict[str, str]:
    return {
        "DATABASE_URL": "postgresql+psycopg://u:db-password@db/jobs",
        "WORKFLOW_FIXER_WEBHOOK_SECRET": "signing-secret",
        "ALLOWED_PROJECTS": "Octo/App, https://github.com/octo/Second,",
    } | changes


def test_settings_are_read_and_never_printed() -> None:
    settings = bot_settings(_variables())
    assert settings == BotSettings(
        "postgresql+psycopg://u:db-password@db/jobs",
        "signing-secret",
        frozenset({"octo/app", "octo/second"}),
    )
    assert "db-password" not in repr(settings)
    assert "signing-secret" not in repr(settings)


@pytest.mark.parametrize("name", ["DATABASE_URL", "WORKFLOW_FIXER_WEBHOOK_SECRET"])
@pytest.mark.parametrize("value", [None, "", "  \n"])
def test_without_one_of_the_two_the_bot_is_off(
    name: str, value: str | None, caplog: pytest.LogCaptureFixture
) -> None:
    variables = _variables()
    if value is None:
        del variables[name]
    else:
        variables[name] = value
    assert bot_settings(variables) is None
    assert f"{name} is missing" in caplog.text
    assert "db-password" not in caplog.text
    assert "signing-secret" not in caplog.text


def test_without_any_setting_the_bot_is_off_silently(caplog: pytest.LogCaptureFixture) -> None:
    assert bot_settings({}) is None
    assert not caplog.records


def test_a_wrong_entry_in_the_list_is_left_out_without_showing_it(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = bot_settings(_variables(ALLOWED_PROJECTS="octo/app,ghp_secret,octo/*"))
    assert settings and settings.projects == {"octo/app"}
    assert "entry 2" in caplog.text
    assert "entry 3" in caplog.text
    assert "ghp_secret" not in caplog.text


def test_an_empty_list_allows_nobody(caplog: pytest.LogCaptureFixture) -> None:
    settings = bot_settings(_variables(ALLOWED_PROJECTS=""))
    assert settings and settings.projects == frozenset()
    assert [record.levelno for record in caplog.records] == [logging.WARNING]


def test_which_problems_the_ai_may_repair(caplog: pytest.LogCaptureFixture) -> None:
    known = ("script-injection", "excessive-permissions")
    assert ai_repairs({}, known) == set(known)  # not set: all
    for nothing in ("", " ", "none", "None"):
        assert ai_repairs({"AI_REPAIRS": nothing}, known) == frozenset()
    assert caplog.text == ""
    some = ai_repairs({"AI_REPAIRS": " Script-Injection, excesive-permissions,"}, known)
    assert some == {"script-injection"}
    assert "AI_REPAIRS: 1 unknown words" in caplog.text and "excesive" not in caplog.text
