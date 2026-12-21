"""Signs the bot in at GitHub: private key -> signed note -> a pass for one project.

Whoever has the private key can act as the bot. So it stays in this file's memory, and no message,
log or error ever shows it.
"""

import asyncio
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import httpx2
import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key

from workflow_fixer.github_files import (
    API,
    MAX_LIST_BYTES,
    AccessRefused,
    Allowance,
    ask_github,
    checked_project,
    read,
    send,
    unexpected_answer,
)

APP_ID_VARIABLE = "WORKFLOW_FIXER_APP_ID"
KEY_FILE_VARIABLE = "WORKFLOW_FIXER_APP_KEY_FILE"

# All that a pass may do, although the GitHub App itself has more rights.
SCAN = {"contents": "read", "checks": "write"}
# For a repair: first only looking. Most repairs find that there is nothing left to do.
LOOK = {"contents": "read", "pull_requests": "read"}
# Only when there is something to write. `workflows` is GitHub's extra right for workflow files.
# GitHub can't limit it to some branches, so staying away from the main branch is up to our code.
WRITE = {"contents": "write", "pull_requests": "write", "workflows": "write"}

# GitHub accepts at most 10 minutes. The note is only used once, right away. It begins a minute ago,
# because this computer's clock could be ahead of GitHub's.
NOTE_SECONDS = 300
CLOCK_DIFFERENCE_SECONDS = 60

_APP_ID = re.compile(r"[0-9]{1,20}")
# GitHub has two formats, and the newer one is long and contains dots. Nothing in here can break out
# of a header.
_PASS = re.compile(r"[A-Za-z0-9_.=-]{1,4000}")
_NAME = re.compile(r"[A-Za-z0-9-]{1,100}")


class InvalidApp(Exception):
    """The settings of the GitHub App can't be used. The message says why, without the key."""


@dataclass(frozen=True)
class SignedIn:
    access: str = field(repr=False)  # the pass
    login: str  # the name that GitHub writes next to everything the bot does


@dataclass(frozen=True)
class GitHubApp:
    app_id: str
    key: RSAPrivateKey = field(repr=False)

    def pass_for(self, project: str, *, transport: httpx2.AsyncBaseTransport | None = None) -> str:
        """A pass for this one project, as a scan needs it. GitHub ends it after an hour."""
        return self.sign_in(project, SCAN, transport=transport).access

    def sign_in(
        self,
        project: str,
        rights: Mapping[str, str],
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> SignedIn:
        """A pass for this one project with exactly these rights."""
        name = checked_project(project)

        async def ask(client: httpx2.AsyncClient) -> SignedIn:
            address = f"{API}/repos/{name}/installation"
            found = await read(client, address, Allowance(MAX_LIST_BYTES))
            if found is None:
                raise AccessRefused("The GitHub App isn't installed on this project.")
            installation, login = _installation(found)
            answer = await send(
                client,
                "POST",
                f"{API}/app/installations/{installation}/access_tokens",
                {"repositories": [name.split("/")[1]], "permissions": dict(rights)},
            )
            return SignedIn(_pass(answer), login)

        return asyncio.run(ask_github(ask, transport, access=self._signed_note()))

    def _signed_note(self) -> str:
        """ "I am this App", signed with the key. Its usual name is JWT, a JSON Web Token."""
        now = int(time.time())
        note = {
            "iss": self.app_id,
            "iat": now - CLOCK_DIFFERENCE_SECONDS,
            "exp": now + NOTE_SECONDS,
        }
        return jwt.encode(note, self.key, algorithm="RS256")


def github_app(variables: Mapping[str, str]) -> GitHubApp | None:
    """The App, or None if there is no App ID. Then the bot only works for public projects."""
    app_id = variables.get(APP_ID_VARIABLE, "").strip()
    if not app_id:
        return None
    if not _APP_ID.fullmatch(app_id):
        raise InvalidApp(f"{APP_ID_VARIABLE} must be a number")
    file = variables.get(KEY_FILE_VARIABLE, "").strip()
    if not file:
        raise InvalidApp(f"{KEY_FILE_VARIABLE} is missing")
    try:
        content = Path(file).read_bytes()
    except (OSError, ValueError):
        # Not the text itself: it could be the key in the wrong place.
        raise InvalidApp(f"the file in {KEY_FILE_VARIABLE} can't be read") from None
    try:
        key = load_pem_private_key(content, password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        key = None
    if not isinstance(key, RSAPrivateKey):
        raise InvalidApp(f"the file in {KEY_FILE_VARIABLE} isn't a private key from GitHub")
    return GitHubApp(app_id, key)


def _installation(answer: bytes) -> tuple[int, str]:
    """The installation's number, and the bot's login, for example `workflow-fixer-erem32[bot]`."""
    try:
        found = json.loads(answer)
        number, name = int(found["id"]), str(found["app_slug"])
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None
    if not _NAME.fullmatch(name):
        raise unexpected_answer()
    return number, f"{name}[bot]"


def _pass(answer: bytes) -> str:
    try:
        token = json.loads(answer)["token"]
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None
    if not isinstance(token, str) or not _PASS.fullmatch(token):
        raise unexpected_answer()
    return token
