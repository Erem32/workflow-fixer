import logging
import traceback
from pathlib import Path

import httpx2
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey, generate_private_key
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    KeySerializationEncryption,
    NoEncryption,
    PrivateFormat,
)
from private_github import BOT, PASS, PrivateGitHub

from workflow_fixer.bot.github_app import LOOK, WRITE, GitHubApp, InvalidApp, github_app
from workflow_fixer.github_files import (
    AccessRefused,
    DownloadError,
    GitHubUnreachable,
    InvalidProject,
    RequestLimitReached,
)

ID, FILE = "WORKFLOW_FIXER_APP_ID", "WORKFLOW_FIXER_APP_KEY_FILE"


def _pem(
    key: RSAPrivateKey | ec.EllipticCurvePrivateKey,
    encryption: KeySerializationEncryption | None = None,
) -> bytes:
    """The text of a key file, as GitHub writes it."""
    return key.private_bytes(
        Encoding.PEM, PrivateFormat.TraditionalOpenSSL, encryption or NoEncryption()
    )


def test_the_key_comes_from_its_file(tmp_path: Path, key: RSAPrivateKey) -> None:
    file = tmp_path / "bot.pem"
    file.write_bytes(_pem(key))
    app = github_app({ID: " 12345\n", FILE: f"{file}\n"})
    assert app is not None
    assert app.app_id == "12345"
    assert app.key.private_numbers() == key.private_numbers()


@pytest.mark.parametrize("variables", [{}, {ID: " "}, {FILE: "/run/secrets/app-key"}])
def test_without_an_id_there_is_no_app(variables: dict[str, str]) -> None:
    assert github_app(variables) is None


def test_wrong_settings_say_what_is_wrong_without_showing_them(
    tmp_path: Path, key: RSAPrivateKey
) -> None:
    files = {
        "empty": b"",
        "text": b"private-content",
        "half": _pem(key)[:300] + b"private-content",
        "other-kind": _pem(ec.generate_private_key(ec.SECP256R1())),
        "with-password": _pem(key, BestAvailableEncryption(b"x")),
    }
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    cases = [({ID: "12345", FILE: str(tmp_path / n)}, "isn't a private key") for n in files]
    cases += [
        ({ID: "12345"}, "KEY_FILE is missing"),
        ({ID: "12345", FILE: str(tmp_path / "nowhere")}, "can't be read"),
        ({ID: "12345", FILE: str(tmp_path)}, "can't be read"),
        # The key itself instead of the name of its file.
        ({ID: "12345", FILE: _pem(key).decode()}, "can't be read"),
        ({ID: "12345", FILE: "private-content\0"}, "can't be read"),
        ({ID: "private-content"}, "must be a number"),
    ]
    for variables, reason in cases:
        with pytest.raises(InvalidApp, match=reason) as raised:
            github_app(variables)
        shown = "".join(traceback.format_exception(raised.value))
        assert "private-content" not in shown
        assert "BEGIN" not in shown
        assert str(tmp_path) not in str(raised.value)


def test_a_pass_is_for_one_project_and_two_rights(app: GitHubApp, github: PrivateGitHub) -> None:
    assert app.pass_for("octo/app") == PASS
    assert github.rights == {
        "repositories": ["app"],
        "permissions": {"contents": "read", "checks": "write"},
    }
    assert github.requests == [
        ("GET", "/repos/octo/app/installation"),
        ("POST", "/app/installations/77/access_tokens"),
    ]


def test_only_a_repair_asks_for_more(app: GitHubApp, github: PrivateGitHub) -> None:
    """Every right is written down here once more, so nobody adds one by mistake."""
    for rights, expected in (
        (LOOK, {"contents": "read", "pull_requests": "read"}),
        (WRITE, {"contents": "write", "pull_requests": "write", "workflows": "write"}),
    ):
        signed_in = app.sign_in("octo/app", rights)
        assert github.rights == {"repositories": ["app"], "permissions": expected}
        assert (signed_in.access, signed_in.login) == (PASS, BOT)
        assert PASS not in repr(signed_in)


def test_not_installed(app: GitHubApp, github: PrivateGitHub) -> None:
    github.installed = False
    with pytest.raises(AccessRefused, match="isn't installed"):
        app.pass_for("octo/app")


def test_a_key_that_does_not_belong_to_the_app(github: PrivateGitHub) -> None:
    wrong = GitHubApp("12345", generate_private_key(public_exponent=65537, key_size=2048))
    with pytest.raises(AccessRefused, match="401"):
        wrong.pass_for("octo/app")
    assert len(github.requests) == 1  # not asked again without the key


def test_a_name_that_is_no_project_is_never_sent(app: GitHubApp, github: PrivateGitHub) -> None:
    with pytest.raises(InvalidProject):
        app.pass_for("octo/app/../../app")
    assert github.requests == []


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (httpx2.Response(422), AccessRefused),  # for example a right the App doesn't have
        (httpx2.Response(403), AccessRefused),
        (httpx2.Response(404), AccessRefused),
        (httpx2.Response(429), RequestLimitReached),
        (httpx2.Response(403, headers={"retry-after": "60"}), RequestLimitReached),
        (httpx2.Response(500), GitHubUnreachable),
        (httpx2.Response(307, headers={"location": "https://api.github.com/x"}), GitHubUnreachable),
        (httpx2.Response(201, content=b"<html>"), GitHubUnreachable),
        (httpx2.Response(201, json={}), GitHubUnreachable),
        (httpx2.Response(201, json=[]), GitHubUnreachable),
        (httpx2.Response(201, json={"token": None}), GitHubUnreachable),
        (httpx2.Response(201, json={"token": "a\r\nX: 1"}), GitHubUnreachable),
    ],
)
def test_no_pass(
    app: GitHubApp, github: PrivateGitHub, answer: httpx2.Response, error: type[Exception]
) -> None:
    github.interrupt = lambda method, path: answer if method == "POST" else None
    with pytest.raises(error):
        app.pass_for("octo/app")
    assert len(github.requests) == 2


@pytest.mark.parametrize(
    "answer",
    [
        b"<html>",
        b"{}",
        b"[]",
        b'{"id": "../x", "app_slug": "bot"}',
        b'{"id": 77}',
        b'{"id": 77, "app_slug": "a\\nb"}',
    ],
)
def test_a_strange_installation_is_not_used(
    app: GitHubApp, github: PrivateGitHub, answer: bytes
) -> None:
    github.interrupt = lambda method, path: httpx2.Response(200, content=answer)
    with pytest.raises(GitHubUnreachable):
        app.pass_for("octo/app")
    assert len(github.requests) == 1


@pytest.mark.parametrize("status", [401, 403, 404, 422, 429, 500])
def test_the_key_and_the_note_are_never_shown(
    app: GitHubApp,
    github: PrivateGitHub,
    key: RSAPrivateKey,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    caplog.set_level(logging.DEBUG)
    github.interrupt = lambda method, path: httpx2.Response(status) if method == "POST" else None
    with pytest.raises(DownloadError) as raised:
        app.pass_for("octo/app")
    shown = "".join(traceback.format_exception(raised.value)) + repr(raised.value)
    shown += repr(app) + str(app) + caplog.text
    assert "RSAPrivateKey" not in shown
    assert "eyJ" not in shown  # how every signed note begins
    assert str(key.private_numbers().d) not in shown
