"""Repairs one workflow file and shows the repair as a pull request. Only a person merges it.

The same job can run twice, and it can be stopped at any point. So nothing is remembered here: each
run looks at what GitHub already has and only does what is missing. GitHub itself refuses a second
branch with the same name and a second open pull request from the same branch.
"""

import hashlib
import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from workflow_fixer.bot.ai_pull_request_text import (
    make_ai_text,
    make_ai_title,
    make_commit_message,
)
from workflow_fixer.bot.github_app import LOOK, WRITE, GitHubApp
from workflow_fixer.bot.pull_request_text import (
    COMMIT_MESSAGE,
    MAX_ACTIONS,
    make_text,
    make_title,
    number_of,
    read_note,
)
from workflow_fixer.bot.repository import OUR_BRANCHES, File, Head, Main, PullRequest, Repository
from workflow_fixer.github_files import AccessRefused, TooBig
from workflow_fixer.llm_client import LLMClient, LLMUnusable, SwitchedOff, UsedUpToday
from workflow_fixer.parser import WorkflowParseError
from workflow_fixer.repair import AI_KINDS, RepairRefused, pin_actions, repair_with_ai
from workflow_fixer.rules import unpinned_action

PROBLEM = unpinned_action.RULE_ID  # repaired by plain code
PROBLEMS = (PROBLEM, *AI_KINDS)  # all others with the AI's help
ROUNDS = 3

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outcome:
    """What has become of the job. `reasons` can contain text from the workflow."""

    what: str
    number: int | None = None  # of the pull request
    reasons: tuple[str, ...] = ()


class KeepsChanging(Exception):
    """Somebody is changing the file right now. Later is better."""


class _Changed(Exception):
    """The file is no longer the one we have repaired."""


@dataclass(frozen=True)
class _Proposal:
    """What the pull request would say and change."""

    after: str
    title: str
    text: str
    message: str  # of the commit
    problems: tuple[str, ...]


@dataclass(frozen=True)
class AI:
    """What an AI repair needs: a client that counts and saves, and the time that is left."""

    client: LLMClient
    time_left: Callable[[], float] = lambda: math.inf


def branch_for(path: str, problem: str = PROBLEM) -> str:
    """`.github/workflows/ci.yml` -> `workflow-fixer/unpinned-action/ci-yml-27d1c4fd56`.

    The number is made from the whole path. So `ci.yml` and `ci.yaml` get different branches, also
    names that only differ in characters a branch can't have. The kind of problem is in the name,
    so an AI repair and a pinning one of the same file never share a branch.
    """
    name = re.sub(r"[^A-Za-z0-9_]+", "-", path.rpartition("/")[2])[:40].strip("-")
    number = hashlib.sha256(path.encode("utf-8", errors="surrogateescape")).hexdigest()[:10]
    return f"{OUR_BRANCHES}{problem}/{name}-{number}"


def repair_file(
    project: str,
    path: str,
    app: GitHubApp,
    problem: str = PROBLEM,
    ai: AI | None = None,
    only_at: str | None = None,
) -> Outcome:
    """Always repairs the newest version on the main branch, whichever push has started this.

    `ai` is needed for the problems in AI_KINDS. LLMBusy and LLMUnreachable are left to the caller:
    later helps. `only_at` is for jobs that have waited: if the main branch has moved on from this
    commit, the newer push has a job of its own, and this one stops.
    """
    if problem not in PROBLEMS:
        raise ValueError(f"no repair for {problem}")
    signed_in = app.sign_in(project, LOOK)
    look = Repository(project, signed_in.access, signed_in.login)
    for left in reversed(range(ROUNDS)):
        try:
            return _one_round(look, path, app, problem, ai, only_at)
        except _Changed:
            continue
        except AccessRefused as error:
            # Somebody was faster: another worker, or a person on our branch. Look again. If it is
            # a missing right instead, it says the same every time.
            if error.status != 422 or not left:
                raise
    raise KeepsChanging


def _one_round(
    look: Repository,
    path: str,
    app: GitHubApp,
    problem: str,
    ai: AI | None,
    only_at: str | None,
) -> Outcome:
    main = look.main()
    if only_at is not None and main.commit != only_at:
        return Outcome("newer_push")
    file = look.file(main.tree, path)
    if file is None:
        return Outcome("file_is_gone")
    branch = branch_for(path, problem)
    known = look.pull_requests(branch)
    now_open = next((pull for pull in known if pull.is_open), None)
    if now_open:
        note = read_note(now_open.text)
        if not now_open.by_bot or (note and note.file == file.sha):
            # Also if the tag has moved since: what somebody is reading must not change.
            return Outcome("already_open", now_open.number)

    refused = _refused(known)
    if refused is None:
        return Outcome("closed_before")
    head = look.head(branch)
    merged = {pull.head for pull in known if pull.merged}
    if problem in AI_KINDS and head and not head.by_bot and head.commit not in merged:
        # Before the AI is asked: its calls are counted.
        return Outcome("somebody_works_on_it", now_open.number if now_open else None)
    try:
        if problem == PROBLEM:
            proposal = _pinning(look, path, file, refused)
        else:
            proposal = _ai_repair(path, file, refused, problem, ai)
    except RepairRefused as error:
        return Outcome("repair_refused", reasons=tuple(error.reasons))
    except (WorkflowParseError, TooBig) as error:
        return Outcome("cannot_be_repaired", reasons=(str(error),))
    if isinstance(proposal, Outcome):
        return proposal

    if head and not head.by_bot and head.commit not in merged:
        return Outcome("somebody_works_on_it", now_open.number if now_open else None)
    return _write(look, app, path, branch, main, file, proposal, head, merged, now_open)


def _pinning(look: Repository, path: str, file: File, refused: set[str]) -> _Proposal | Outcome:
    repair = pin_actions(
        file.text,
        path,
        unwanted=lambda action: number_of(action) in refused,
        access=look.access,
    )
    if not repair.changes:
        return Outcome("nothing_to_repair", reasons=repair.problems)
    if len({change.before for change in repair.changes}) > MAX_ACTIONS:
        return Outcome("cannot_be_repaired", reasons=("there are too many different actions",))
    title, text = make_title(path, repair.changes), make_text(path, file.sha, repair)
    return _Proposal(repair.after, title, text, COMMIT_MESSAGE, repair.problems)


def _ai_repair(
    path: str, file: File, refused: set[str], problem: str, ai: AI | None
) -> _Proposal | Outcome:
    if ai is None:
        return Outcome("ai_unavailable", reasons=("the worker has no AI",))
    try:
        repair = repair_with_ai(
            AI_KINDS[problem],
            file.text,
            path,
            ai.client,
            unwanted=lambda mark: mark in refused,
            time_left=ai.time_left,
        )
    except SwitchedOff:
        return Outcome("ai_switched_off")
    except UsedUpToday:
        return Outcome("waiting_for_tomorrow")
    except LLMUnusable as error:
        return Outcome("ai_unavailable", reasons=(str(error),))
    if not repair.places:
        return Outcome("nothing_to_repair", reasons=repair.problems)
    title = make_ai_title(problem, path, repair)
    text = make_ai_text(problem, path, file.sha, repair)
    message = make_commit_message(problem)
    return _Proposal(repair.after, title, text, message, repair.problems)


def _refused(known: list[PullRequest]) -> set[str] | None:
    """The actions or places that somebody has said no to, by closing a pull request unmerged.

    None means all of them: the bot's line is gone, so nobody knows any more which ones.
    """
    refused: set[str] = set()
    for pull in known:
        if pull.by_bot and not pull.is_open and not pull.merged:
            note = read_note(pull.text)
            if note is None:
                return None
            refused |= note.marks
    return refused


def _write(
    look: Repository,
    app: GitHubApp,
    path: str,
    branch: str,
    main: Main,
    file: File,
    proposal: _Proposal,
    head: Head | None,
    merged: set[str],
    now_open: PullRequest | None,
) -> Outcome:
    signed_in = app.sign_in(look.project, WRITE)
    write = Repository(look.project, signed_in.access, signed_in.login)

    # An earlier run could have come this far and then stopped.
    there = look.file(head.tree, path) if head and head.commit not in merged else None
    if there is None or there.text != proposal.after:
        # On top of what the branch has. So nothing has to be overwritten, and GitHub can refuse it
        # if the branch has changed. The content is that of the main branch, with the repair.
        parents = [head.commit, main.commit] if head else [main.commit]
        commit = write.commit(main, parents, path, file, proposal.after, proposal.message)
        _still_the_same(look, main, path, file)
        write.move(branch, commit, exists=head is not None)

    title, text, problems = proposal.title, proposal.text, proposal.problems
    if now_open is None:
        return Outcome("opened", write.open(branch, main, title, text), problems)
    if (now_open.title, now_open.text) != (title, text):
        write.change_text(now_open.number, title, text)
    return Outcome("updated", now_open.number, problems)


def _still_the_same(look: Repository, main: Main, path: str, file: File) -> None:
    """Asked as late as possible. A push after this starts the next job, which updates it."""
    newest = look.main()
    if newest.commit == main.commit:
        return
    now = look.file(newest.tree, path)
    if now is None or (now.sha, now.mode) != (file.sha, file.mode):
        _log.info("The file has changed in the meantime. Start again.")
        raise _Changed
