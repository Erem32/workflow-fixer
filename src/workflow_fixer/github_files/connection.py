"""Talks to GitHub: the only place that opens a connection.

Every address, also one GitHub sends us on to, must belong to GitHub. Only api.github.com ever gets
the token or the bot's pass. Time and size are limited.
"""

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Generator, Mapping
from typing import Any

import httpx2

TIME_LIMIT_SECONDS = 10.0
MAX_LIST_BYTES = 3_000_000
MAX_REDIRECTS = 3
MAX_CONNECTIONS = 10

API_HOST = "api.github.com"
API = f"https://{API_HOST}"
ALLOWED_HOSTS = {API_HOST, "raw.githubusercontent.com"}

# Optional. Its own name, so it never picks up a token that was meant for another program.
TOKEN_VARIABLE = "WORKFLOW_FIXER_GITHUB_TOKEN"

_TOKEN = re.compile(r"[A-Za-z0-9_]+")

_log = logging.getLogger(__name__)


class DownloadError(Exception):
    """GitHub gave us nothing we can use. The message says why, in words for the visitor."""


class InvalidProject(DownloadError):
    """The text is not the name of a GitHub project."""


class ProjectNotFound(DownloadError):
    """The project or the commit doesn't exist, or is private."""


class TooBig(DownloadError):
    """More files or text than we accept."""


class RequestLimitReached(DownloadError):
    """GitHub answers no more requests for now."""


class AccessRefused(DownloadError):
    """GitHub knows who is asking, but says no: the bot's key, its rights or its pass don't fit.

    With `status` 422 it can also mean that something is already there, or has changed meanwhile.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class GitHubUnreachable(DownloadError):
    """GitHub didn't answer, was too slow, or answered something unexpected."""


async def ask_github[T](
    questions: Callable[[httpx2.AsyncClient], Awaitable[T]],
    transport: httpx2.AsyncBaseTransport | None = None,
    *,
    access: str | None = None,
) -> T:
    """Open a connection, run `questions` with it, and stop after 10 seconds in all.

    `access` is what the bot signs in with. Without it, the optional token from the settings is
    used. `transport` lets tests replace the internet.
    """
    auth = _OptionalToken(_token()) if access is None else _BotAccess(access)
    client = httpx2.AsyncClient(
        transport=transport,
        auth=auth,
        # Uncompressed, so a small answer can't unfold into a huge one.
        headers={"User-Agent": "workflow-fixer", "Accept-Encoding": "identity"},
        limits=httpx2.Limits(max_connections=MAX_CONNECTIONS),
        timeout=TIME_LIMIT_SECONDS,
        follow_redirects=False,  # `read` follows them itself and checks each address
    )
    try:
        # The client's own timeout starts again with every piece of data. This one covers it all.
        async with asyncio.timeout(TIME_LIMIT_SECONDS), client:
            return await questions(client)
    except TimeoutError:
        raise GitHubUnreachable(
            f"GitHub took longer than {TIME_LIMIT_SECONDS:g} seconds. Try again later."
        ) from None
    except httpx2.HTTPError:
        raise GitHubUnreachable("GitHub can't be reached right now. Try again later.") from None


def _token() -> str:
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if token and not _TOKEN.fullmatch(token):
        # Without this check, the error about a forbidden character would show the token.
        _log.warning("%s is not a GitHub token, so it isn't used.", TOKEN_VARIABLE)
        return ""
    return token


class _BotAccess(httpx2.Auth):
    """Adds the bot's pass to requests for api.github.com, and to no others.

    If GitHub refuses it, that is an error. Asking again without it would only say that a private
    project doesn't exist, and hide the real reason.
    """

    def __init__(self, access: str) -> None:
        self._access = access

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        if request.url.host == API_HOST:
            request.headers["Authorization"] = f"Bearer {self._access}"
        yield request


class _OptionalToken(httpx2.Auth):
    """Adds the token to requests for api.github.com, and to no others."""

    def __init__(self, token: str) -> None:
        self._token = token

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        if not self._token or request.url.host != API_HOST:
            yield request
            return
        request.headers["Authorization"] = f"Bearer {self._token}"
        response = yield request
        if response.status_code == 401 or (
            response.status_code == 403 and not _is_request_limit(response)
        ):
            # The token has expired, or this project's owner doesn't accept it. Public files can
            # also be read without one.
            _log.warning("GitHub refused the token (%d). Trying without.", response.status_code)
            del request.headers["Authorization"]
            yield request


class Allowance:
    """How many bytes may still arrive. Several downloads can share one."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.left = limit

    def take(self, count: int) -> None:
        self.left -= count
        if self.left < 0:
            raise self.used_up()

    def used_up(self) -> TooBig:
        return TooBig(f"That is too much to check. The limit is {self.limit // 1_000_000} MB.")


async def read(
    client: httpx2.AsyncClient, address: str, allowance: Allowance, *, raw: bool = False
) -> bytes | None:
    """The content at this address, or None if there is nothing (404).

    `raw` asks the API for a file itself, instead of a description of it.
    """
    url = _checked(address)
    headers = {"Accept": "application/vnd.github.raw+json"} if raw else {}
    for _ in range(MAX_REDIRECTS + 1):
        async with client.stream("GET", url, headers=headers) as response:
            if response.has_redirect_location:  # for example a project that was renamed
                url = _checked(response.headers["location"], base=url)
                continue
            if response.status_code == 404:
                return None
            if response.status_code != 200:
                raise _refusal(response)
            return await _content(response, allowance)
    raise unexpected_answer()


async def send(
    client: httpx2.AsyncClient, method: str, address: str, data: Mapping[str, Any]
) -> bytes:
    """Change something at GitHub, and return its answer. Never follows a redirect."""
    request = client.stream(
        method,
        _checked(address),
        content=json.dumps(data).encode(),
        headers={"Accept": "application/vnd.github+json", "Content-Type": "application/json"},
    )
    async with request as response:
        if response.status_code in {200, 201}:
            return await _content(response, Allowance(MAX_LIST_BYTES))
        # 404 and 422: GitHub also says this when a right is missing.
        if response.status_code in {404, 422}:
            raise _access_refused(response)
        raise _refusal(response)


async def _content(response: httpx2.Response, allowance: Allowance) -> bytes:
    content = bytearray()
    async for piece in response.aiter_bytes():
        allowance.take(len(piece))  # stops in the middle of a download if need be
        content += piece
    return bytes(content)


def _checked(address: str, base: httpx2.URL | None = None) -> httpx2.URL:
    """The address, if it is one of GitHub's. Nobody may send us anywhere else."""
    try:
        url = base.join(address) if base else httpx2.URL(address)
    except httpx2.InvalidURL:
        raise unexpected_answer() from None
    if url.scheme != "https" or url.host not in ALLOWED_HOSTS or url.port or url.userinfo:
        raise unexpected_answer()
    return url


def _refusal(response: httpx2.Response) -> DownloadError:
    status, headers = response.status_code, response.headers
    if _is_request_limit(response):
        hourly_limit = headers.get("x-ratelimit-remaining") == "0"
        which = "GitHub's hourly limit" if hourly_limit else "GitHub's limit"
        return RequestLimitReached(f"{which} for requests is used up. Try again {_when(headers)}.")
    if status in {401, 403} and "authorization" in response.request.headers:
        return _access_refused(response)
    if status in {403, 451}:
        return ProjectNotFound("GitHub has blocked access to this project.")
    return GitHubUnreachable(f"GitHub has a problem right now (error {status}). Try again later.")


def _access_refused(response: httpx2.Response) -> AccessRefused:
    status = response.status_code
    return AccessRefused(f"GitHub refused access (error {status}).", status)


def _is_request_limit(response: httpx2.Response) -> bool:
    headers = response.headers
    return response.status_code == 429 or (
        response.status_code == 403
        and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers)
    )


def _when(headers: httpx2.Headers) -> str:
    try:
        if "retry-after" in headers:
            seconds = float(headers["retry-after"])
        else:
            seconds = float(headers["x-ratelimit-reset"]) - time.time()
        minutes = max(1, round(seconds / 60))
    except (KeyError, ValueError, OverflowError):
        return "later"
    return "in about a minute" if minutes == 1 else f"in about {minutes} minutes"


def unexpected_answer() -> GitHubUnreachable:
    return GitHubUnreachable("GitHub gave an unexpected answer. Try again later.")
