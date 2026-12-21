"""Reads and writes one project at GitHub, piece by piece.

What can't happen here, whatever the rest of the bot asks for: writing to a branch that isn't the
bot's, changing a file outside `.github/workflows`, overwriting a branch, deleting or merging.
GitHub can't limit the bot's rights like this, so these few functions do.
"""

import asyncio
import base64
import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx2

from workflow_fixer.github_files import (
    API,
    MAX_LIST_BYTES,
    Allowance,
    GitHubUnreachable,
    ProjectNotFound,
    ask_github,
    checked_project,
    read,
    send,
    unexpected_answer,
)

FOLDER = ".github/workflows"
OUR_BRANCHES = "workflow-fixer/"

# GitHub signs what an App writes through its API. The second name is GitHub itself.
_SIGNED_BY_GITHUB = "web-flow"

_SHA = re.compile(r"[0-9a-f]{40}")
_OUR_BRANCH = re.compile(rf"{OUR_BRANCHES}[a-z0-9-]+/[A-Za-z0-9_-]+")
_NORMAL_FILES = {"100644", "100755"}  # not a link to another file


@dataclass(frozen=True)
class Main:
    """The newest state of the project's main branch."""

    branch: str
    commit: str
    tree: str


@dataclass(frozen=True)
class File:
    text: str
    sha: str
    mode: str


@dataclass(frozen=True)
class Head:
    """The newest commit of a branch."""

    commit: str
    tree: str
    by_bot: bool


@dataclass(frozen=True)
class PullRequest:
    number: int
    is_open: bool
    merged: bool
    by_bot: bool
    head: str  # the commit its branch had last
    title: str
    text: str


@dataclass(frozen=True)
class Repository:
    project: str
    access: str = field(repr=False)
    login: str  # the bot's own name at GitHub

    def __post_init__(self) -> None:
        if checked_project(self.project) != self.project:
            raise ValueError("project must be owner/name")

    # Reading

    def main(self) -> Main:
        async def ask(client: httpx2.AsyncClient) -> tuple[Any, Any]:
            project = await _json(client, self._address())
            # Without a branch, GitHub takes the main one. So its name never gets into an address.
            return project, await _json(client, self._address("/commits?per_page=1"))

        project, commits = self._ask(ask)
        if project is None or commits is None:
            raise ProjectNotFound(f"GitHub doesn't know {self.project}.")
        with _as_expected():
            newest = commits[0]
            return Main(
                _text(project["default_branch"]),
                _sha(newest["sha"]),
                _sha(newest["commit"]["tree"]["sha"]),
            )

    def file(self, tree: str, path: str) -> File | None:
        """A file as this state of the project has it, or None if it isn't a normal file there."""
        *folders, name = _checked_file(path).split("/")

        async def ask(client: httpx2.AsyncClient) -> File | None:
            here = tree
            for folder in folders:
                entry = await self._entry(client, here, folder)
                if entry is None or entry["type"] != "tree":
                    return None
                here = _sha(entry["sha"])
            entry = await self._entry(client, here, name)
            if entry is None or entry["mode"] not in _NORMAL_FILES:
                return None
            sha = _sha(entry["sha"])
            content = await read(
                client, self._address(f"/git/blobs/{sha}"), Allowance(MAX_LIST_BYTES), raw=True
            )
            if content is None:
                raise unexpected_answer()
            return File(content.decode("utf-8", errors="surrogateescape"), sha, entry["mode"])

        return self._ask(ask)

    async def _entry(self, client: httpx2.AsyncClient, tree: str, name: str) -> Any:
        listing = await _json(client, self._address(f"/git/trees/{tree}"))
        with _as_expected():
            if listing is None or listing["truncated"]:
                raise unexpected_answer()
            return next((entry for entry in listing["tree"] if entry["path"] == name), None)

    def head(self, branch: str) -> Head | None:
        """The newest commit of one of our branches, or None if the branch doesn't exist."""

        async def ask(client: httpx2.AsyncClient) -> tuple[Any, Any]:
            found = await _json(client, self._address(f"/git/ref/heads/{_checked_branch(branch)}"))
            if found is None:
                return None, None
            with _as_expected():
                commit = _sha(found["object"]["sha"])
            return commit, await _json(client, self._address(f"/commits/{commit}"))

        commit, found = self._ask(ask)
        if commit is None:
            return None
        with _as_expected():
            return Head(commit, _sha(found["commit"]["tree"]["sha"]), self._is_ours(found))

    def _is_ours(self, commit: Any) -> bool:
        """Signed by GitHub in the bot's name. Anybody can write a name into a commit, but not sign
        it, and somebody who changes our commit is named as the one who did it."""
        author, committer = commit["author"] or {}, commit["committer"] or {}
        return (
            author.get("login") == self.login
            and committer.get("login") in {self.login, _SIGNED_BY_GITHUB}
            and commit["commit"]["verification"]["verified"] is True
        )

    def pull_requests(self, branch: str) -> list[PullRequest]:
        """All pull requests from this branch, also closed ones. The newest comes first."""
        owner = self.project.partition("/")[0]
        address = self._address(
            f"/pulls?state=all&head={owner}:{_checked_branch(branch)}&per_page=100"
        )
        answer = self._ask(lambda client: _json(client, address))
        if not isinstance(answer, list):  # never take a strange answer for "there are none"
            raise unexpected_answer()
        with _as_expected():
            return [
                PullRequest(
                    number=int(found["number"]),
                    is_open=found["state"] == "open",
                    merged=found["merged_at"] is not None,
                    by_bot=(found["user"] or {}).get("login") == self.login,
                    head=_sha(found["head"]["sha"]),
                    title=_text(found["title"]),
                    text=found["body"] or "",
                )
                for found in answer
                # GitHub filters too, but a wrong answer here could mean a second pull request.
                if found["head"]["ref"] == branch
            ]

    # Writing. Nobody sees anything of the first one before `move`.

    def commit(
        self, main: Main, parents: Sequence[str], path: str, file: File, text: str, message: str
    ) -> str:
        """A new commit: the main branch, with `text` in this one file. No branch has it yet."""
        content = text.encode()
        expected = hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()
        blob = {"content": base64.b64encode(content).decode(), "encoding": "base64"}
        if self._write("POST", "/git/blobs", blob) != expected:
            # Git's number for a content. Another number means another content.
            raise GitHubUnreachable("GitHub saved something else than we sent.")
        entry = {"path": _checked_file(path), "mode": file.mode, "type": "blob", "sha": expected}
        tree = self._write("POST", "/git/trees", {"base_tree": main.tree, "tree": [entry]})
        new = {"message": message, "tree": tree, "parents": list(parents)}
        # No author: then GitHub writes the bot's name and signs it.
        return self._write("POST", "/git/commits", new)

    def move(self, branch: str, commit: str, *, exists: bool) -> None:
        """Let the branch point to this commit. GitHub refuses (422) if it exists already, or if
        somebody else's newer commit would get lost."""
        name = f"heads/{_checked_branch(branch)}"
        if exists:
            self._write("PATCH", f"/git/refs/{name}", {"sha": commit, "force": False}, sha=False)
        else:
            self._write("POST", "/git/refs", {"ref": f"refs/{name}", "sha": commit}, sha=False)

    def open(self, branch: str, main: Main, title: str, text: str) -> int:
        """GitHub refuses (422) a second open pull request from the same branch."""
        new = {"title": title, "body": text, "head": _checked_branch(branch), "base": main.branch}
        answer = self._send("POST", "/pulls", new)
        with _as_expected():
            return int(answer["number"])

    def change_text(self, number: int, title: str, text: str) -> None:
        self._send("PATCH", f"/pulls/{number:d}", {"title": title, "body": text})

    # The connection

    def _address(self, path: str = "") -> str:
        return f"{API}/repos/{self.project}{path}"

    def _ask[T](self, questions: Callable[[httpx2.AsyncClient], Awaitable[T]]) -> T:
        return asyncio.run(ask_github(questions, access=self.access))

    def _send(self, method: str, path: str, data: Mapping[str, Any]) -> Any:
        answer = self._ask(lambda client: send(client, method, self._address(path), data))
        with _as_expected():
            return json.loads(answer)

    def _write(self, method: str, path: str, data: Mapping[str, Any], *, sha: bool = True) -> str:
        answer = self._send(method, path, data)
        if not sha:
            return ""
        with _as_expected():
            return _sha(answer["sha"])


class _as_expected:
    """Everything GitHub answers could look different than we think. Then we try again later."""

    def __enter__(self) -> None:
        pass

    def __exit__(self, kind: type[BaseException] | None, error: object, trace: object) -> None:
        if kind and issubclass(kind, (AttributeError, LookupError, TypeError, ValueError)):
            raise unexpected_answer() from None


async def _json(client: httpx2.AsyncClient, address: str) -> Any:
    """None only means that there is nothing at this address (404)."""
    answer = await read(client, address, Allowance(MAX_LIST_BYTES))
    if answer is None:
        return None
    with _as_expected():
        content = json.loads(answer)
    if content is None:
        raise unexpected_answer()
    return content


def _sha(value: Any) -> str:
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise unexpected_answer()
    return value


def _text(value: Any) -> str:
    if not isinstance(value, str):
        raise unexpected_answer()
    return value


def is_workflow_file(path: str) -> bool:
    """Directly in the folder, and a name that GitHub would run."""
    folder, _, name = path.rpartition("/")
    return (
        folder == FOLDER
        and name.endswith((".yml", ".yaml"))
        and len(name) <= 255
        and name.isprintable()
    )


def _checked_file(path: str) -> str:
    if not is_workflow_file(path):
        raise ValueError("the bot only works in .github/workflows")
    return path


def _checked_branch(branch: str) -> str:
    if not _OUR_BRANCH.fullmatch(branch):
        raise ValueError("this isn't one of the bot's branches")
    return branch
