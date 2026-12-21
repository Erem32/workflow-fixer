"""Does the jobs that `POST /github` saved. The scheduler hands them out one after another.

    python -m workflow_fixer.bot.worker          works until it is stopped
    python -m workflow_fixer.bot.worker --drain  stops when nothing is left to do

It needs the database's address in DATABASE_URL. With the settings of the GitHub App it also opens
private projects and shows the result on GitHub. Without them it only saves the result. For the
projects in REPAIR_PROJECTS it also opens pull requests. With a Gemini key in the file named by
GEMINI_KEY_FILE (or in GEMINI_API_KEY on this computer), it also repairs the problems in `AI_KINDS`,
within the limits in the database (`bot/ai_limits.py`). AI_REPAIRS can leave out some of them.
"""

import asyncio
import logging
import os
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial, wraps
from pathlib import Path
from typing import Any, Concatenate

from distributed_cloud_scheduler import worker as scheduler
from distributed_cloud_scheduler.__main__ import create_event_loop
from distributed_cloud_scheduler.jobs import MAX_PAYLOAD_BYTES
from distributed_cloud_scheduler.tasks import TaskError
from pydantic import JsonValue, ValidationError

from workflow_fixer.bot.ai_limits import AILimits, Pace, tomorrow
from workflow_fixer.bot.github_app import GitHubApp, InvalidApp, github_app
from workflow_fixer.bot.jobs import (
    REPAIR_FILE,
    SCAN_COMMIT,
    Jobs,
    NotSaved,
    kind_of,
    settings_problems,
)
from workflow_fixer.bot.messages import (
    AI_REPAIRS_VARIABLE,
    COMMIT,
    DATABASE_VARIABLE,
    REPAIRS_VARIABLE,
    Push,
    ai_repairs,
    repair_projects,
)
from workflow_fixer.bot.pull_request import (
    AI,
    PROBLEMS,
    KeepsChanging,
    Outcome,
    repair_file,
)
from workflow_fixer.bot.report import make_check, show_check
from workflow_fixer.bot.repository import is_workflow_file
from workflow_fixer.github_files import (
    AccessRefused,
    GitHubUnreachable,
    InvalidProject,
    NoWorkflows,
    ProjectNotFound,
    RequestLimitReached,
    TooBig,
    download_workflows,
)
from workflow_fixer.llm_client import (
    Answer,
    LLMBusy,
    LLMClient,
    LLMUnreachable,
    RequestFields,
    Send,
)
from workflow_fixer.pipeline import scan_files
from workflow_fixer.repair import AI_KINDS
from workflow_fixer.report import fit_report, json_report, visible

# How the scheduler treats our jobs. A variable with the same name changes the value.
DEFAULTS = {
    # The most the scheduler allows. An AI repair fits in, see REPAIR_SECONDS.
    "WORKER_TASK_TIMEOUT_SECONDS": "240",
    # How long a job belongs to a worker. If that worker dies, nobody else takes the job before.
    "WORKER_LEASE_SECONDS": "300",
    # The pause before the next attempt: first 1 to 2 minutes, then 2 to 4, then always 2.5 to 5.
    # All 20 attempts together take about 68 minutes, so they outlast GitHub's hourly limit.
    "EXECUTION_RETRY_BASE_SECONDS": "120",
    "EXECUTION_RETRY_MAX_SECONDS": "300",
}

# Shorter than the scheduler's limit, so we can say ourselves what happens next. A Gemini call may
# take 60 seconds, so 2 fit into the AI's part. If more are needed, no new try starts, the job is
# tried again, and the saved answers let it go on where it stopped, without new calls.
SCAN_SECONDS = 200.0
REPAIR_SECONDS = 200.0
# The AI's part of it. The rest is left for GitHub: reading before, writing after.
AI_SECONDS = 150.0

# Where the worker finds the key in Azure, and the name used on this computer for real tests.
KEY_FILE_VARIABLE = "GEMINI_KEY_FILE"
KEY_VARIABLE = "GEMINI_API_KEY"

# One push never leads to more pull requests than somebody can read. The first files by name.
MAX_REPAIRS = 10
MAX_REASONS = 20
MAX_REASON = 500  # characters

# A mistake in our own program, missing rights or a missing commit usually stay as they are. So we
# don't use up all 20 attempts for them.
ATTEMPTS_WITHOUT_HOPE = 3

# When Google is busy, a file gets at most 4 calls: at once, after the scheduler's first pause of 1
# to 2 minutes, and after each of these. Then the next push asks again.
WAIT_FOR_GOOGLE = (timedelta(minutes=30), timedelta(hours=3))
_PACE = Pace()

type _Handler[**More] = Callable[
    Concatenate[dict[str, JsonValue], int, More], Coroutine[Any, Any, dict[str, JsonValue]]
]

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Repairs:
    """Where pull requests may be opened, and where their jobs are saved.

    `send` asks Gemini. Without it, there are no AI repairs. `ai` are the problems it may repair.
    """

    projects: frozenset[str]
    database_url: str = field(repr=False)
    send: Send | None = field(default=None, repr=False)
    ai: frozenset[str] = frozenset(AI_KINDS)


def _explained[**More](handler: _Handler[More]) -> _Handler[More]:
    """Every error as a short word for the scheduler, and whether trying again makes sense."""

    @wraps(handler)
    async def explained(
        payload: dict[str, JsonValue], attempt: int, /, *args: More.args, **more: More.kwargs
    ) -> dict[str, JsonValue]:
        try:
            return await handler(payload, attempt, *args, **more)
        except TaskError:
            raise
        except InvalidProject:
            raise TaskError("invalid_payload", retryable=False) from None
        except ProjectNotFound:
            # Right after a push, GitHub could need a moment before it knows the commit everywhere.
            code = "commit_not_found"
        except RequestLimitReached:
            raise TaskError("github_limit_reached", retryable=True) from None
        except GitHubUnreachable:
            raise TaskError("github_unreachable", retryable=True) from None
        except AccessRefused as error:
            _log.error("%s Check the GitHub App's rights and where it is installed.", error)
            code = "github_app_refused"
        except KeepsChanging:
            raise TaskError("file_keeps_changing", retryable=True) from None
        except LLMBusy:
            # Google's own limit for now. The pauses between attempts are minutes.
            raise TaskError("ai_busy", retryable=True) from None
        except LLMUnreachable:
            code = "ai_unreachable"
        except NotSaved:
            code = "repairs_not_saved"
        except TimeoutError:
            code = "too_slow"
        except Exception as error:
            _log.error("The job failed: %s", kind_of(error))
            code = "unexpected_error"
        raise TaskError(code, retryable=attempt < ATTEMPTS_WITHOUT_HOPE)

    return explained


@_explained
async def scan_commit(
    payload: dict[str, JsonValue],
    attempt: int,
    *,
    app: GitHubApp | None = None,
    repairs: Repairs | None = None,
) -> dict[str, JsonValue]:
    """Check the workflows of one commit. The result is the report of `wg scan --format json`.

    With `app`, the result is first shown on GitHub and then saved. With `repairs`, there is also a
    new job for each file that the bot can perhaps repair.
    """
    match payload:
        case {"project": str(project), "commit": str(commit)} if COMMIT.fullmatch(commit):
            pass
        case _:
            raise TaskError("invalid_payload", retryable=False)
    async with asyncio.timeout(SCAN_SECONDS):
        # In a thread of its own, so the worker still hears the signal to stop.
        result, weak = await asyncio.to_thread(_scan, project, commit, app)
        if app and repairs and project in repairs.projects and weak:
            # After the check, so that one is never late. If the worker dies here, the job starts
            # again, and nothing is saved twice.
            await _save_repairs(repairs.database_url, Push(project, commit), weak)
    return result


@_explained
async def repair(
    payload: dict[str, JsonValue],
    attempt: int,
    *,
    app: GitHubApp | None = None,
    repairs: Repairs | None = None,
) -> dict[str, JsonValue]:
    """Repair one file and open a pull request, or find out why not. The result says which."""
    match payload:
        case {"project": str(project), "file": str(file), "problem": str(problem)} if (
            problem in PROBLEMS and is_workflow_file(file)
        ):
            pass
        case _:
            raise TaskError("invalid_payload", retryable=False)
    waited = payload.get("waited", 0)  # how often it has already waited for Google
    if type(waited) is not int or not 0 <= waited <= len(WAIT_FOR_GOOGLE):
        raise TaskError("invalid_payload", retryable=False)
    with_ai = problem in AI_KINDS
    calls = 0
    # Asked again here, so that switching off also counts for jobs that are already waiting.
    if app is None or repairs is None or project not in repairs.projects:
        outcome = Outcome("switched_off")
    elif with_ai and problem not in repairs.ai:
        outcome = Outcome("switched_off", reasons=(f"{AI_REPAIRS_VARIABLE} doesn't name it",))
    elif with_ai:
        commit = str(payload["commit"]) if waited else None
        outcome, calls, busy = await _with_ai(project, file, problem, app, repairs, commit)
        if busy and not waited and attempt == 1:
            raise busy
        if busy:
            outcome = await _wait_for_google(repairs.database_url, payload, outcome, waited)
        elif outcome.what == "waiting_for_tomorrow":
            await _wait(repairs.database_url, payload, problem, file)
    else:
        async with asyncio.timeout(REPAIR_SECONDS):
            outcome = await asyncio.to_thread(repair_file, project, file, app)
    reasons = [visible(reason)[:MAX_REASON] for reason in outcome.reasons[:MAX_REASONS]]
    number = f", pull request {outcome.number}" if outcome.number else ""
    used = f", {calls} AI calls" if with_ai else ""
    _log.info("%s %s %s: %s%s%s", project, problem, visible(file), outcome.what, number, used)
    for reason in reasons:
        _log.info("  %s", reason)
    result: dict[str, JsonValue] = {
        "outcome": outcome.what,
        "pull_request": outcome.number,
        "reasons": [*reasons],
    }
    if with_ai:
        result["ai_calls"] = calls
    return result


async def _with_ai(
    project: str, file: str, problem: str, app: GitHubApp, repairs: Repairs, only_at: str | None
) -> tuple[Outcome, int, LLMBusy | LLMUnreachable | None]:
    """The repair with the AI, how many new calls it made, and the error if Google was busy."""
    if repairs.send is None:
        return Outcome("ai_unavailable", reasons=("the worker has no Gemini key",)), 0, None
    send = repairs.send
    deadline = time.monotonic() + AI_SECONDS

    def paced(fields: RequestFields) -> Answer:
        _PACE.wait()
        return send(fields)

    def work() -> tuple[Outcome, int, LLMBusy | LLMUnreachable | None]:
        # One connection for the whole job: it counts the calls and keeps the answers.
        with AILimits(repairs.database_url) as limits:
            if not limits.switch().on:
                # Before anything is asked, also at GitHub.
                return Outcome("ai_switched_off"), 0, None
            client = LLMClient(limits, paced, limits)
            ai = AI(client, time_left=lambda: deadline - time.monotonic())
            try:
                outcome = repair_file(project, file, app, problem, ai, only_at)
                return outcome, client.new_calls, None
            except (LLMBusy, LLMUnreachable) as error:
                # The number only: Google's own words could repeat something from the question.
                said = f"Google answered {error.code}" if error.code else "Google can't be reached"
                _log.info("%s. AI calls of this attempt: %d", said, client.new_calls)
                return Outcome("google_busy", reasons=(said,)), client.new_calls, error
            except Exception:
                _log.info("AI calls of this attempt: %d", client.new_calls)
                raise

    async with asyncio.timeout(REPAIR_SECONDS):
        return await asyncio.to_thread(work)


async def _wait_for_google(
    database_url: str, payload: dict[str, JsonValue], busy: Outcome, waited: int
) -> Outcome:
    """Google was busy more than once in a row: the same job again, much later."""
    if waited >= len(WAIT_FOR_GOOGLE):
        return Outcome("google_was_busy", reasons=(*busy.reasons, "The next push asks again"))
    at = datetime.now(UTC) + WAIT_FOR_GOOGLE[waited]
    push = Push(str(payload["project"]), str(payload["commit"]))
    jobs = Jobs(database_url)
    try:
        problem, file = str(payload["problem"]), str(payload["file"])
        await jobs.save_for_google(push, problem, file, at, waited + 1)
    finally:
        await jobs.close()
    return Outcome(
        "waiting_for_google", reasons=(*busy.reasons, f"Again at {at:%Y-%m-%d %H:%M} UTC")
    )


async def _wait(database_url: str, payload: dict[str, JsonValue], problem: str, file: str) -> None:
    """Today's AI calls are used up: the same job again, tomorrow."""
    at = tomorrow(datetime.now(UTC))
    jobs = Jobs(database_url)
    try:
        push = Push(str(payload["project"]), str(payload["commit"]))
        if await jobs.save_for_later(push, problem, file, at):
            _log.info("Today's AI calls are used up. It is tried again at %s.", at.isoformat())
    finally:
        await jobs.close()


async def _save_repairs(database_url: str, push: Push, weak: list[tuple[str, str]]) -> None:
    """One job for each file and kind of problem. At most MAX_REPAIRS for one push."""
    if len(weak) > MAX_REPAIRS:
        _log.warning("%d repairs are possible. Now the first %d.", len(weak), MAX_REPAIRS)
    jobs = Jobs(database_url)
    try:
        for problem in PROBLEMS:
            files = [file for kind, file in weak[:MAX_REPAIRS] if kind == problem]
            await jobs.save_repairs(push, problem, files)
    finally:
        await jobs.close()


def _scan(
    project: str, commit: str, app: GitHubApp | None
) -> tuple[dict[str, JsonValue], list[tuple[str, str]]]:
    """The report, and the (kind of problem, file) that the bot can perhaps repair."""
    access = app.pass_for(project) if app else None
    files: dict[str, str] = {}
    nothing_checked = []
    try:
        files = download_workflows(project, commit, access=access)
    except (NoWorkflows, TooBig) as reason:
        # Trying again gives the same. And it is a result: the report says why nothing was checked.
        nothing_checked = [str(reason)]
    results, errors = scan_files(files)
    errors += nothing_checked
    if app and access:
        # Before saving: if GitHub doesn't take it, the job is tried again.
        check = make_check(files, results, errors)
        show_check(project, commit, check, app_id=app.app_id, access=access)
    weak = [
        (problem, workflow.path)
        for workflow, findings in results
        if is_workflow_file(workflow.path)
        for problem in PROBLEMS
        if any(finding.rule_id == problem for finding in findings)
    ]
    return fit_report(json_report(results, errors), MAX_PAYLOAD_BYTES), weak


def gemini(variables: Mapping[str, str]) -> Send | None:
    """The sender with the key, or None. The key is never shown, not even its length."""
    key = variables.get(KEY_VARIABLE, "")
    if name := variables.get(KEY_FILE_VARIABLE):
        try:
            key = Path(name).read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            _log.error("The Gemini key can't be read from %s.", KEY_FILE_VARIABLE)
            return None
    if not key.strip():
        return None
    # Only here, so that Google's package is only loaded where it is used.
    from workflow_fixer.llm_client.gemini_sender import GeminiSender

    return GeminiSender(key)


def _admit_due(database_url: str) -> None:
    """Jobs saved for later whose time has come become normal ones. KEDA woke us for them."""

    async def admit() -> int:
        jobs = Jobs(database_url)
        try:
            return await jobs.admit_due()
        finally:
            await jobs.close()

    try:
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            admitted = runner.run(admit())
    except Exception as error:
        # The jobs wait. The next start tries again.
        _log.error("Jobs saved for later can't be admitted: %s", kind_of(error))
        return
    if admitted:
        _log.info("%d jobs saved for later are due now.", admitted)


def main() -> None:
    for name, value in DEFAULTS.items():
        os.environ.setdefault(name, value)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    # Its own line for every request would only repeat what we write ourselves.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    # Google's package repeats a setting that we don't use.
    logging.getLogger("google_genai").setLevel(logging.WARNING)
    try:
        app = github_app(os.environ)
        if app is None:
            _log.warning("No GitHub App: results are saved, but not shown on GitHub.")
        database_url = os.environ.get(DATABASE_VARIABLE, "")
        repairs = Repairs(
            repair_projects(os.environ),
            database_url,
            gemini(os.environ),
            ai_repairs(os.environ, AI_KINDS),
        )
        if app and not repairs.projects:
            _log.info("No pull requests: %s is empty.", REPAIRS_VARIABLE)
        if repairs.projects and repairs.send is None:
            _log.info("No AI repairs: there is no Gemini key.")
        _admit_due(database_url)
        scheduler.main(
            {
                SCAN_COMMIT: partial(scan_commit, app=app, repairs=repairs),
                REPAIR_FILE: partial(repair, app=app, repairs=repairs),
            }
        )
    except InvalidApp as error:
        _log.error("The worker can't start: %s", error)
    except ValidationError as error:
        _log.error("The worker can't start: %s", settings_problems(error))
    except Exception as error:
        _log.error("The worker stopped: %s", kind_of(error))
    else:
        return
    raise SystemExit(1)


if __name__ == "__main__":
    main()
