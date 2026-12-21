"""The website: one page, the address it asks for a scan, and the address GitHub writes to.

Start it on your own computer with:
    uvicorn workflow_fixer.web.app:app
"""

import logging
import math
import os
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import ClientDisconnect

from workflow_fixer.bot.messages import (
    MAX_MESSAGE_BYTES,
    BotSettings,
    Ignored,
    Unreadable,
    bot_settings,
    read_push,
    signature_fits,
)
from workflow_fixer.github_files import (
    AccessRefused,
    DownloadError,
    GitHubUnreachable,
    InvalidProject,
    NoWorkflows,
    ProjectNotFound,
    RequestLimitReached,
    TooBig,
    checked_project,
    download_workflows,
)
from workflow_fixer.pipeline import scan_files
from workflow_fixer.report import json_report
from workflow_fixer.web.scans import Refused, Scans, in_words
from workflow_fixer.web.visitors import Limit, visitor_address

if TYPE_CHECKING:
    from workflow_fixer.bot.jobs import Jobs

_log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"

MAX_SCANS_PER_MINUTE = 10
MAX_VISITORS = 10_000

# Set this to "1" only where a proxy really adds each visitor's address, as Azure's does.
BEHIND_PROXY = "WORKFLOW_FIXER_BEHIND_PROXY"

# Azure sets this itself, for example to workflow-fixer--c4d83ba0-12-1.
VERSION = "CONTAINER_APP_REVISION"

STATUS_CODES: dict[type[DownloadError], int] = {
    InvalidProject: 400,
    ProjectNotFound: 404,
    NoWorkflows: 404,
    TooBig: 413,
    GitHubUnreachable: 502,
    AccessRefused: 502,  # only the bot signs in, so a visitor never sees this
    RequestLimitReached: 503,
}

SAFETY_HEADERS = {
    # The browser may only load our own files and refuses scripts written into the page. The last
    # line also forbids turning text into HTML. So even a mistake in our script can't run a
    # stranger's text.
    "Content-Security-Policy": "; ".join(
        [
            "default-src 'none'",
            "script-src 'self'",
            "style-src 'self'",
            "img-src 'self'",
            "connect-src 'self'",
            "form-action 'self'",
            "base-uri 'none'",
            "frame-ancestors 'none'",
            "require-trusted-types-for 'script'; trusted-types 'none'",
        ]
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

# What the bot needs, or None while it is switched off.
_bot: "tuple[BotSettings, Jobs] | None" = None


@asynccontextmanager
async def _bot_while_running(_: FastAPI) -> AsyncIterator[None]:
    """Switch the bot on if it has its settings. The website itself never depends on it."""
    global _bot
    settings = bot_settings(os.environ)
    if settings is None:
        yield
        return
    # Only now: without the bot, the website needs neither the scheduler nor a database.
    from workflow_fixer.bot.jobs import InvalidDatabase, Jobs

    try:
        jobs = Jobs(settings.database_url)
    except InvalidDatabase as error:
        _log.error("The bot is off: %s", error)
        yield
        return
    _bot = settings, jobs
    try:
        yield
    finally:
        _bot = None
        await jobs.close()


# FastAPI's own help pages load scripts from another server, so they stay off.
app = FastAPI(
    title="workflow-fixer",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_bot_while_running,
)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def add_safety_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers.update(SAFETY_HEADERS)
    return response


@app.get("/")
def page() -> FileResponse:
    return FileResponse(STATIC / "index.html")


# `async` here and below: these answers don't need a free thread, so scans can't hold them up.
@app.get("/health")
async def health() -> dict[str, str]:
    """For the cloud: is the website running? It asks nobody else, so GitHub can't break it.

    While two versions run side by side, the name tells the deploy which one has answered.
    """
    return {"status": "ok", "version": os.environ.get(VERSION, "local")}


@app.get("/api/scan")
async def scan_project(request: Request, project: str = "") -> Response:
    """The same JSON as `wg scan --format json`. If nothing was checked, `errors` says why."""
    try:
        name = checked_project(project)  # costs nothing, so a typing mistake doesn't count
        _count_visitor(request)
        answer, age = await scans.answer(name)
    except InvalidProject as error:
        return _json(STATUS_CODES[InvalidProject], _report_of(error))
    except Refused as refusal:
        wait = {"Retry-After": str(math.ceil(refusal.retry_after))}
        return _json(refusal.status, _report_of(refusal), wait)
    return _json(answer.status, answer.body, {"Age": str(age)})


@app.get("/github")
async def bot_ready() -> Response:
    """Is the bot on, and could it save a job? The deploy asks this before a version goes online."""
    if _bot is None:
        raise HTTPException(404)
    _, jobs = _bot
    if await jobs.ready():
        return _result(200, "ready")
    return _result(503, "the database can't be used")


@app.post("/github")
async def hear_from_github(request: Request) -> Response:
    """GitHub tells us about a push. We only save a job, because GitHub waits 10 seconds at most."""
    if _bot is None:
        raise HTTPException(404)
    settings, jobs = _bot
    try:
        body = await _message(request)
    except ClientDisconnect:
        return _result(400, "the message ended too early")
    if body is None:
        return _result(413, "the message is too big")
    if not signature_fits(settings.secret, body, request.headers.get("x-hub-signature-256")):
        return _result(403, "the signature doesn't fit")
    try:
        push = read_push(request.headers.get("x-github-event"), body, settings.projects)
    except Unreadable as error:
        return _result(400, str(error))
    except Ignored as reason:
        return _result(200, f"ignored: {reason}")

    from workflow_fixer.bot.jobs import NotSaved

    try:
        created = await jobs.save(push)
    except NotSaved:
        return _result(503, "not saved, send it again later")
    return _result(202, "saved") if created else _result(200, "already there")


async def _message(request: Request) -> bytes | None:
    """The content, or None if it is too big. We count ourselves: Content-Length can be wrong."""
    body = bytearray()
    async for piece in request.stream():
        body += piece
        if len(body) > MAX_MESSAGE_BYTES:
            return None
    return bytes(body)


def _result(status: int, result: str) -> Response:
    return JSONResponse({"result": result}, status, {"Cache-Control": "no-store"})


def _count_visitor(request: Request) -> None:
    address = visitor_address(
        request.client.host if request.client else "",
        request.headers.getlist("x-forwarded-for"),
        behind_proxy=os.environ.get(BEHIND_PROXY) == "1",
    )
    if wait := visitors.seconds_to_wait(address):
        raise Refused(
            f"You can check {MAX_SCANS_PER_MINUTE} projects per minute. "
            f"Try again {in_words(wait)}.",
            status=429,
            retry_after=wait,
        )


# Reading a big file needs much memory and the whole processor, so only one scan does it at a time.
# The others can still download meanwhile.
_one_at_a_time = threading.Lock()


def _scan(project: str) -> tuple[int, bytes]:
    """Download and check one project. This can take long, so it runs in a thread of its own."""
    try:
        files = download_workflows(project)
    except DownloadError as error:
        return STATUS_CODES[type(error)], _report_of(error)
    with _one_at_a_time:
        return 200, json_report(*scan_files(files)).encode()


def _report_of(error: Exception) -> bytes:
    return json_report([], [str(error)]).encode()


def _json(status: int, body: bytes, headers: dict[str, str] | None = None) -> Response:
    # The browser must ask again each time. Only this server decides how long an answer is good.
    return Response(
        body,
        status,
        media_type="application/json",
        headers={"Cache-Control": "no-store"} | (headers or {}),
    )


visitors = Limit(MAX_SCANS_PER_MINUTE, 60, max_keys=MAX_VISITORS)
scans = Scans(_scan)
