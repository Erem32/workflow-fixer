"""Catches pushes whose message got lost, for example because the database was away.

    python -m workflow_fixer.bot.lookout

GitHub doesn't send a message again by itself. So a timer starts this every few minutes: it asks
for the newest commit of each project's main branch and saves the same job that the website would
have saved. If the job is already there, nothing happens.
"""

import asyncio
import logging
import os
from collections.abc import Iterable

from distributed_cloud_scheduler.__main__ import create_event_loop

from workflow_fixer.bot.github_app import GitHubApp, InvalidApp, github_app
from workflow_fixer.bot.jobs import InvalidDatabase, Jobs, NotSaved
from workflow_fixer.bot.messages import (
    DATABASE_VARIABLE,
    PROJECTS_VARIABLE,
    Push,
    allowed_projects,
)
from workflow_fixer.github_files import DownloadError, newest_commit

_log = logging.getLogger(__name__)


def find_pushes(projects: Iterable[str], app: GitHubApp | None) -> tuple[list[Push], int]:
    """The newest commit of each project, and how many projects GitHub didn't answer for."""
    pushes, failed = [], 0
    for project in sorted(projects):
        try:
            access = app.pass_for(project) if app else None
            commit = newest_commit(project, access=access)
        except DownloadError as error:
            # One project with a problem must not hide the others.
            _log.error("%s: %s", project, error)
            failed += 1
        else:
            pushes.append(Push(project, commit))
    return pushes, failed


async def save_missing(jobs: Jobs, pushes: Iterable[Push]) -> None:
    try:
        for push in pushes:
            created = await jobs.save(push)
            state = "was missed, saved now" if created else "already there"
            _log.info("%s %s: %s", push.project, push.commit[:7], state)
    finally:
        await jobs.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Its own line for every request would only repeat what we write ourselves.
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    try:
        app = github_app(os.environ)
        jobs = Jobs(os.environ.get(DATABASE_VARIABLE, ""))
        projects = allowed_projects(os.environ.get(PROJECTS_VARIABLE, ""))
        pushes, failed = find_pushes(projects, app)
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(save_missing(jobs, pushes))
    except (InvalidApp, InvalidDatabase) as error:
        _log.error("The lookout can't start: %s", error)
    except NotSaved:
        pass  # `save` has already said why
    else:
        if projects and not failed:
            return
    raise SystemExit(1)


if __name__ == "__main__":
    main()
