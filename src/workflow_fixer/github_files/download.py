"""Downloads the workflow files of one GitHub project into memory.

GitHub allows only 60 API requests per hour without a token, and 5,000 with one. So one request asks
for the list of files, and the files themselves come from raw.githubusercontent.com, which doesn't
count. Only api.github.com ever gets the token.

The bot signs in with a pass for one project, which may be private. Then the files come from the API
too: raw.githubusercontent.com would need a key inside the address, where it is easily written to a
log.

The project's name comes from a stranger. It is checked before it becomes part of an address, and
every address, also one GitHub sends us on to, must belong to GitHub.
"""

import asyncio
import json
import re
from functools import partial
from pathlib import PurePosixPath
from typing import Any

import httpx2

from workflow_fixer.github_files.connection import (
    API,
    MAX_LIST_BYTES,
    Allowance,
    DownloadError,
    GitHubUnreachable,
    InvalidProject,
    ProjectNotFound,
    TooBig,
    ask_github,
    read,
    unexpected_answer,
)

MAX_FILES = 100
MAX_TOTAL_BYTES = 1_000_000

# GitHub cuts a longer list off without saying so, and files would be missing from the result.
LIST_CUT_OFF_AT = 1_000

# No slash, %, ?, # or space can get through, so the name can't change the rest of the address.
_PROJECT = re.compile(
    r"(?:https://github\.com/)?([A-Za-z0-9][A-Za-z0-9_-]{0,38}/[A-Za-z0-9._-]{1,100})"
)
_COMMIT = re.compile(r"[0-9a-f]{40}")


class NoWorkflows(DownloadError):
    """The project exists, but there is nothing to check."""


def checked_project(project: str) -> str:
    """`owner/name`, also from `https://github.com/owner/name`. Anything else is refused."""
    match = _PROJECT.fullmatch(project)
    if not match or match[1].split("/")[1] in {".", ".."}:
        raise InvalidProject(
            "Type a project as owner/name, for example pallets/flask, "
            "or paste its address: https://github.com/pallets/flask"
        )
    return match[1]


def download_workflows(
    project: str,
    ref: str | None = None,
    *,
    access: str | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> dict[str, str]:
    """Return path and text of every workflow file, sorted by path.

    `project` is `owner/name` or `https://github.com/owner/name`. `ref` is a full commit ID, and
    without it the default branch is read. `access` is the bot's pass. Only with it are private
    projects read. `transport` lets tests replace the internet.
    """
    name = checked_project(project)
    if ref is not None and not _COMMIT.fullmatch(ref):
        raise ValueError("ref must be a full commit ID of 40 characters")
    questions = partial(_download, project=name, ref=ref, signed_in=access is not None)
    return asyncio.run(ask_github(questions, transport, access=access))


async def _download(
    client: httpx2.AsyncClient, project: str, ref: str | None, signed_in: bool
) -> dict[str, str]:
    address = f"{API}/repos/{project}/contents/.github/workflows" + (f"?ref={ref}" if ref else "")
    answer = await read(client, address, Allowance(MAX_LIST_BYTES))
    if answer is None:
        raise await _why_nothing_was_found(client, project, ref)

    files = _workflow_files(answer, project if signed_in else None)
    if not signed_in and any("?" in address for address, _ in files.values()):
        # Only a private project's files have a pass in their address. The token should only read
        # public ones. If somebody gave it more rights, strangers must still not see those files.
        raise _unknown(f"a public project called {project}")
    if not files:
        raise _no_workflows(project)
    if len(files) > MAX_FILES:
        raise TooBig(f"{project} has {len(files)} workflow files. The limit is {MAX_FILES}.")
    allowance = Allowance(MAX_TOTAL_BYTES)
    if sum(size for _, size in files.values()) > allowance.left:
        raise allowance.used_up()

    # All at once, over at most MAX_CONNECTIONS connections. They share one allowance.
    texts = await asyncio.gather(
        *(_read_file(client, address, allowance, signed_in) for address, _ in files.values())
    )
    return dict(zip(files, texts, strict=True))


def _workflow_files(answer: bytes, project: str | None) -> dict[str, tuple[str, int]]:
    """From GitHub's list of the folder: path -> (download address, size in bytes).

    With `project`, the addresses are those of the API.
    """

    def address(entry: Any) -> str:
        if project is None:
            return str(entry["download_url"])
        if not _COMMIT.fullmatch(entry["sha"]):  # a file's number looks like a commit's
            raise unexpected_answer()
        return f"{API}/repos/{project}/git/blobs/{entry['sha']}"

    try:
        entries: Any = json.loads(answer)
        if not isinstance(entries, list):  # `.github/workflows` is a file, not a folder
            return {}
        if len(entries) >= LIST_CUT_OFF_AT:
            raise TooBig("The folder .github/workflows has too many files to list them all.")
        found = {
            str(entry["path"]): (address(entry), int(entry["size"]))
            for entry in entries
            # GitHub only runs files directly in this folder that end in .yml or .yaml.
            # Another project linked into the folder has no download address.
            if PurePosixPath(entry["name"]).suffix in {".yml", ".yaml"} and entry["download_url"]
        }
    except (KeyError, TypeError, ValueError):
        raise unexpected_answer() from None
    return dict(sorted(found.items()))


async def _read_file(
    client: httpx2.AsyncClient, address: str, allowance: Allowance, signed_in: bool
) -> str:
    content = await read(client, address, allowance, raw=signed_in)
    if content is None:
        raise GitHubUnreachable("A workflow file disappeared during the download. Try again.")
    # A file that isn't UTF-8 must not stop the others. This keeps each wrong byte as a special
    # character that YAML forbids, so the parser reports this one file as broken.
    return content.decode("utf-8", errors="surrogateescape")


async def _why_nothing_was_found(
    client: httpx2.AsyncClient, project: str, ref: str | None
) -> DownloadError:
    """GitHub gives the same answer, 404, for a missing project and a missing folder."""
    address = f"{API}/repos/{project}" + (f"/git/commits/{ref}" if ref else "")
    if await read(client, address, Allowance(MAX_LIST_BYTES)) is not None:
        return _no_workflows(project)
    what = f"the commit {ref} in {project}" if ref else f"a public project called {project}"
    return _unknown(what)


def _unknown(what: str) -> ProjectNotFound:
    return ProjectNotFound(f"GitHub doesn't know {what}. Check the spelling. Is it private?")


def _no_workflows(project: str) -> NoWorkflows:
    return NoWorkflows(
        f"{project} has no workflow files in .github/workflows, so nothing was checked. "
        "This doesn't say whether the project is safe."
    )
