"""Decides what a message from GitHub means for us. Everything in it is untrusted until the
signature fits.

Nothing here needs the database, so the website can run without one.
"""

import hashlib
import hmac
import json
import logging
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from workflow_fixer.github_files import InvalidProject, checked_project

MAX_MESSAGE_BYTES = 1_000_000

# The scheduler's worker reads the same name.
DATABASE_VARIABLE = "DATABASE_URL"
SECRET_VARIABLE = "WORKFLOW_FIXER_WEBHOOK_SECRET"
PROJECTS_VARIABLE = "ALLOWED_PROJECTS"
# Where the bot may also open pull requests. Empty means nowhere: that is the off switch.
REPAIRS_VARIABLE = "REPAIR_PROJECTS"
# Which kinds of problems the AI may repair, for example `script-injection`. Missing means all of
# them, `none` means none. The switch in the database still counts for all together.
AI_REPAIRS_VARIABLE = "AI_REPAIRS"

COMMIT = re.compile(r"[0-9a-f]{40}")
_NO_COMMIT = "0" * 40  # what GitHub sends when a branch was deleted

_log = logging.getLogger(__name__)


class Ignored(Exception):
    """A real message from GitHub, but there is nothing to do."""


class Unreadable(Exception):
    """The signature fits, but this isn't a push message as GitHub describes it."""


@dataclass(frozen=True)
class BotSettings:
    """What the bot needs. The two secrets never show up when this is printed."""

    database_url: str = field(repr=False)
    secret: str = field(repr=False)
    projects: frozenset[str]


@dataclass(frozen=True)
class Push:
    project: str  # owner/name in lower case, so one project has only one name
    commit: str


def bot_settings(variables: Mapping[str, str]) -> BotSettings | None:
    """The settings, or None if the bot is switched off. An empty value counts as missing."""
    database_url = variables.get(DATABASE_VARIABLE, "").strip()
    secret = variables.get(SECRET_VARIABLE, "").strip()
    if not database_url or not secret:
        if database_url or secret:
            missing = SECRET_VARIABLE if database_url else DATABASE_VARIABLE
            _log.warning("The bot is off: %s is missing.", missing)
        return None
    return BotSettings(database_url, secret, allowed_projects(variables.get(PROJECTS_VARIABLE, "")))


def repair_projects(variables: Mapping[str, str]) -> frozenset[str]:
    return _projects(variables.get(REPAIRS_VARIABLE, ""), REPAIRS_VARIABLE)


def ai_repairs(variables: Mapping[str, str], known: Iterable[str]) -> frozenset[str]:
    """The kinds of problems the AI may repair. A word nobody knows never switches anything on."""
    text = variables.get(AI_REPAIRS_VARIABLE)
    if text is None:
        return frozenset(known)
    words = {word.strip().lower() for word in text.split(",")} - {"", "none"}
    if words - set(known):
        _log.warning("%s: %d unknown words.", AI_REPAIRS_VARIABLE, len(words - set(known)))
    return frozenset(words & set(known))


def allowed_projects(text: str) -> frozenset[str]:
    """`owner/name, owner/other` as a set."""
    projects = _projects(text, PROJECTS_VARIABLE)
    if not projects:
        _log.warning("%s names no project, so every push is ignored.", PROJECTS_VARIABLE)
    return projects


def _projects(text: str, variable: str) -> frozenset[str]:
    projects = set()
    for number, entry in enumerate(text.split(","), start=1):
        if entry.strip():
            try:
                projects.add(checked_project(entry.strip()).lower())
            except InvalidProject:
                # Not the text itself: it could be a secret in the wrong place.
                _log.warning("%s: entry %d is not owner/name.", variable, number)
    return frozenset(projects)


def signature_fits(secret: str, body: bytes, signature: str | None) -> bool:
    """Was this message signed by somebody who knows the secret?

    `signature` is the header X-Hub-Signature-256, for example `sha256=757107ea0eb2...`.
    """
    if not secret or not signature:
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    # compare_digest takes the same time however many characters fit, so nobody can guess the
    # signature piece by piece. As bytes, because it raises an error for text like "é".
    return hmac.compare_digest(expected.encode(), signature.encode())


def read_push(event: str | None, body: bytes, projects: frozenset[str]) -> Push:
    """The commit to scan. Only call this when the signature fits."""
    if event != "push":
        raise Ignored("only pushes count")
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        raise Unreadable("not JSON") from None
    match message:
        case {
            "ref": str(ref),
            "after": str(commit),
            "repository": {"full_name": str(name), "default_branch": str(default_branch)},
        }:
            project = name.lower()
        case _:
            raise Unreadable("not a push message")
    if project not in projects:
        raise Ignored("this project is not on the list")
    # The whole text, because a tag can have the same name: refs/tags/main.
    if ref != f"refs/heads/{default_branch}":
        raise Ignored("not the default branch")
    if commit == _NO_COMMIT:
        raise Ignored("the branch was deleted")
    if not COMMIT.fullmatch(commit):
        raise Unreadable("not a commit")
    return Push(project, commit)
