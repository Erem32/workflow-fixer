"""Asks GitHub which commit a tag or a branch points to now."""

import asyncio
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass

import httpx2

from workflow_fixer.github_files.connection import (
    API,
    MAX_LIST_BYTES,
    Allowance,
    ProjectNotFound,
    TooBig,
    ask_github,
    read,
    unexpected_answer,
)
from workflow_fixer.github_files.download import checked_project

MAX_VERSIONS = 50
# A tag can point to another tag. Real ones do that once at most.
MAX_TAG_CHAIN = 5

# Stricter than Git: nothing in here can change the rest of an address or end a YAML comment.
_REF = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+-]*(?:/[A-Za-z0-9_][A-Za-z0-9._+-]*)*")
_COMMIT = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Version:
    """One version of an action, as a workflow names it: `actions/checkout` and `v4`."""

    project: str
    ref: str


@dataclass(frozen=True)
class Lookup:
    """GitHub's answer: the commit, or else the reason why there is no single one."""

    commit: str | None
    problem: str = ""


def is_ref(text: str) -> bool:
    """Could this be the name of a tag or a branch that we dare to ask for?"""
    return len(text) <= 200 and ".." not in text and _REF.fullmatch(text) is not None


def find_commits(
    versions: Iterable[Version],
    *,
    access: str | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> dict[Version, Lookup]:
    """Each version with its commit. `access` is the bot's pass. `transport` lets tests replace the
    internet.

    One version costs two or three of the 60 requests GitHub allows per hour without a token.
    """
    wanted = list(dict.fromkeys(versions))
    for version in wanted:
        if checked_project(version.project) != version.project or not is_ref(version.ref):
            raise ValueError(f"not a version we can ask for: {version!r}")
    if len(wanted) > MAX_VERSIONS:
        raise TooBig(f"These are {len(wanted)} different actions. The limit is {MAX_VERSIONS}.")
    if not wanted:
        return {}

    async def ask(client: httpx2.AsyncClient) -> list[Lookup]:
        return await asyncio.gather(*(_look_up(client, version) for version in wanted))

    answers = asyncio.run(ask_github(ask, transport, access=access))
    return dict(zip(wanted, answers, strict=True))


def newest_commit(
    project: str,
    *,
    access: str | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> str:
    """The newest commit of the project's main branch. `access` is the bot's pass."""
    name = checked_project(project)

    async def ask(client: httpx2.AsyncClient) -> str:
        # Without a branch, GitHub takes the main one, whatever its name is.
        address = f"{API}/repos/{name}/commits?per_page=1"
        answer = await read(client, address, Allowance(MAX_LIST_BYTES))
        if answer is None:
            raise ProjectNotFound(f"GitHub doesn't know {name}. Is it private?")
        try:
            commit = str(json.loads(answer)[0]["sha"])
        except (IndexError, KeyError, TypeError, ValueError):
            raise unexpected_answer() from None
        if not _COMMIT.fullmatch(commit):
            raise unexpected_answer()
        return commit

    return asyncio.run(ask_github(ask, transport, access=access))


async def _look_up(client: httpx2.AsyncClient, version: Version) -> Lookup:
    project, ref = version.project, version.ref
    if ref.startswith(("refs/tags/", "refs/heads/")):
        places = [ref.removeprefix("refs/")]
    else:
        places = [f"tags/{ref}", f"heads/{ref}"]
    answers = await asyncio.gather(*(_commit_at(client, project, place) for place in places))
    commits = {commit for commit in answers if commit}
    if not commits:
        return Lookup(
            None,
            f"GitHub knows no tag or branch {ref} in {project}. "
            "Check the spelling. Is the project private?",
        )
    if len(commits) > 1:
        return Lookup(None, f"{project} has a tag and a branch called {ref}, with different code")
    return Lookup(commits.pop())


async def _commit_at(client: httpx2.AsyncClient, project: str, place: str) -> str | None:
    """`place` is `tags/v4` or `heads/main`. None if it doesn't exist."""
    answer = await read(client, f"{API}/repos/{project}/git/ref/{place}", Allowance(MAX_LIST_BYTES))
    for _ in range(MAX_TAG_CHAIN + 1):
        if answer is None:
            return None
        kind, sha = _target(answer)
        if kind == "commit":
            return sha
        if kind != "tag":
            raise unexpected_answer()
        # An annotated tag is an object of its own, with its own number. The commit is behind it.
        answer = await read(
            client, f"{API}/repos/{project}/git/tags/{sha}", Allowance(MAX_LIST_BYTES)
        )
    raise unexpected_answer()


def _target(answer: bytes) -> tuple[str, str]:
    try:
        target = json.loads(answer)["object"]
        kind, sha = str(target["type"]), str(target["sha"])
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None
    if not _COMMIT.fullmatch(sha):
        raise unexpected_answer()
    return kind, sha
