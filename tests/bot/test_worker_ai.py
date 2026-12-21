"""The whole way of an AI repair: a real PostgreSQL with the worker's own user, a made-up GitHub
with a real history, and a made-up Gemini. Nothing reaches the internet."""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml
from ai_fakes import MadeUpGemini, answer
from distributed_cloud_scheduler.__main__ import create_event_loop
from distributed_cloud_scheduler.config import Settings
from distributed_cloud_scheduler.tasks import TaskError
from distributed_cloud_scheduler.worker import run_worker
from git_github import FOLDER, GitGitHub
from pydantic import SecretStr

from workflow_fixer.bot import worker
from workflow_fixer.bot.ai_limits import command
from workflow_fixer.bot.github_app import LOOK, SCAN, WRITE, GitHubApp
from workflow_fixer.bot.jobs import Jobs
from workflow_fixer.bot.messages import Push
from workflow_fixer.bot.pull_request import branch_for
from workflow_fixer.llm_client import LLMBusy, LLMError, LLMUnreachable

type Sql = Callable[[str], list[dict[str, object]]]
type Work = Callable[..., None]

EXAMPLE = Path(__file__).parents[1] / "examples/script-injection/issue-title-in-run"
BAD = (EXAMPLE / "bad/.github/workflows/triage.yml").read_text(encoding="utf-8")
GOOD = (EXAMPLE / "good/.github/workflows/triage.yml").read_text(encoding="utf-8")
PATH = f"{FOLDER}/triage.yml"
HERE = frozenset({"octo/app"})
GOOD_ANSWER = answer(
    'title="$TITLE"\n'
    'if [[ "$title" == *"?"* ]]; then\n'
    "  gh issue edit ${{ github.event.issue.number }} --add-label question"
    " --repo ${{ github.repository }}\n"
    "fi\n",
    TITLE="${{ github.event.issue.title }}",
)
CHECKOUT = "      - uses: actions/checkout@v4\n"


@pytest.fixture
def website(address_of: Callable[[str], str], database_url: str, sql: Sql) -> str:
    """The website's address. The AI is on, with 30 calls a day, and nothing used yet."""
    sql("TRUNCATE ai_calls, ai_answers")
    command(["on", "30"], database_url)
    return address_of("website")


@pytest.fixture
def work(app: GitHubApp, address_of: Callable[[str], str]) -> Work:
    """One start of the worker, with this made-up Gemini. It ends when nothing is due."""

    def start(gemini: MadeUpGemini | Exception | None, **more: Any) -> None:
        address = address_of("worker")
        send = gemini if not isinstance(gemini, Exception) else _raising(gemini)
        both: dict[str, Any] = {"app": app, "repairs": worker.Repairs(HERE, address, send, **more)}
        handlers = {
            "scan_commit": partial(worker.scan_commit, **both),
            "repair_file": partial(worker.repair, **both),
        }
        settings = Settings(database_url=SecretStr(address), _env_file=None)
        with asyncio.Runner(loop_factory=create_event_loop) as runner:
            runner.run(_admit(address))  # as worker.main does before it starts
            runner.run(run_worker(settings, handlers=handlers, drain=True))

    return start


async def _admit(address: str) -> None:
    jobs = Jobs(address)
    try:
        await jobs.admit_due()
    finally:
        await jobs.close()


def _raising(error: Exception) -> MadeUpGemini:
    return MadeUpGemini([error] * 3 if isinstance(error, LLMError) else [])


def _push(git: GitGitHub, address: str, files: dict[str, str | None]) -> str:
    commit = git.push(files, "a push")

    async def save() -> bool:
        jobs = Jobs(address)
        try:
            return await jobs.save(Push("octo/app", commit))
        finally:
            await jobs.close()

    with asyncio.Runner(loop_factory=create_event_loop) as runner:
        assert runner.run(save())
    return commit


def _ai_jobs(sql: Sql) -> list[dict[str, Any]]:
    return sql(
        "SELECT status, result_metadata AS result, error_info->>'code' AS code, scheduled_at,"
        " payload FROM jobs WHERE payload->>'problem' <> 'unpinned-action' ORDER BY created_at"
    )


def _its_time_has_come(sql: Sql) -> None:
    sql(
        "UPDATE jobs SET scheduled_at = now() - interval '1 s', ready_at = now() - interval '1 s'"
        " WHERE status = 'SCHEDULED'"
    )
    sql("UPDATE jobs SET next_attempt_at = now() - interval '1 s' WHERE status = 'RETRY_WAIT'")


def test_a_push_leads_to_one_pull_request_with_the_ai_repair(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)

    [pull] = git.pulls
    assert pull.branch == branch_for(PATH, "script-injection")
    assert pull.title == "Pass outside text to the script as a variable in triage.yml"
    assert "An AI (Google Gemini, `gemini-3.8-flash`) wrote this repair." in pull.body
    assert "Plain code checked it, no AI judged it. Nothing was run." in pull.body
    assert "no AI was used" not in pull.body
    assert "<!-- workflow-fixer file=" in pull.body and " places=" in pull.body
    _, after = git.changed_by(pull)[PATH]
    assert yaml.safe_load(after or "") == yaml.safe_load(GOOD)
    assert "[skip ci]" in git.history.commits[pull.head].message
    [job] = _ai_jobs(sql)
    assert job["result"] == {"outcome": "opened", "pull_request": 1, "reasons": [], "ai_calls": 1}
    assert sql("SELECT calls FROM ai_calls") == [{"calls": 1}]
    assert list(git.passes.values()) == [SCAN, LOOK, WRITE]

    # The next push: the pull request is open and the file unchanged. Nothing is asked.
    _push(git, website, {"README.md": "y"})
    work(gemini)
    assert len(gemini.questions) == 1 and len(git.pulls) == 1
    assert _ai_jobs(sql)[1]["result"]["outcome"] == "already_open"


def test_closing_means_no_for_this_step(work: Work, git: GitGitHub, website: str, sql: Sql) -> None:
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    git.pulls[0].state = "closed"
    _push(git, website, {PATH: BAD + "      - run: echo done\n"})
    work(gemini)
    assert len(git.pulls) == 1 and len(gemini.questions) == 1
    assert _ai_jobs(sql)[1]["result"]["outcome"] == "nothing_to_repair"
    assert "You closed a pull request" in _ai_jobs(sql)[1]["result"]["reasons"][0]


def test_the_ai_is_not_asked_while_a_person_works_on_the_branch(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    git.push({"notes.txt": "mine"}, "my own commit", git.pulls[0].branch)
    _push(
        git, website, {PATH: BAD.replace('title="', 'the_title="').replace("$title", "$the_title")}
    )
    work(gemini)
    assert len(gemini.questions) == 1
    assert _ai_jobs(sql)[1]["result"]["outcome"] == "somebody_works_on_it"


def test_switched_off_nothing_is_sent_and_github_is_not_even_asked(
    work: Work, git: GitGitHub, website: str, sql: Sql, database_url: str
) -> None:
    command(["off"], database_url)
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    assert gemini.questions == []
    assert git.pulls == []
    assert list(git.passes.values()) == [SCAN]
    assert _ai_jobs(sql)[0]["result"]["outcome"] == "ai_switched_off"


def test_at_the_daily_limit_the_job_waits_until_tomorrow(
    work: Work, git: GitGitHub, website: str, sql: Sql, database_url: str
) -> None:
    command(["on", "1"], database_url)
    sql("INSERT INTO ai_calls VALUES (((now() AT TIME ZONE 'UTC') - interval '8 hours')::date, 1)")
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    assert gemini.questions == [] and git.pulls == []
    today, later = _ai_jobs(sql)
    assert today["result"]["outcome"] == "waiting_for_tomorrow"
    assert later["status"] == "SCHEDULED"
    expected = datetime.combine(
        (datetime.now(UTC) - timedelta(hours=8)).date() + timedelta(days=1),
        datetime.min.time().replace(hour=8, minute=5),
        UTC,
    )
    assert later["scheduled_at"] == expected

    # Tomorrow: new calls, and KEDA wakes the worker, which admits the job.
    sql("TRUNCATE ai_calls")
    _its_time_has_come(sql)
    work(gemini)
    assert len(git.pulls) == 1 and len(gemini.questions) == 1
    assert _ai_jobs(sql)[1]["result"]["outcome"] == "opened"


def test_without_a_key_there_is_no_ai_repair(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    _push(git, website, {PATH: BAD})
    work(None)
    assert git.pulls == []
    assert _ai_jobs(sql)[0]["result"]["outcome"] == "ai_unavailable"


def test_googles_own_limit_means_later(work: Work, git: GitGitHub, website: str, sql: Sql) -> None:
    _push(git, website, {PATH: BAD})
    work(LLMBusy("Gemini answered 429: quota"))
    [job] = _ai_jobs(sql)
    assert (job["status"], job["code"]) == ("RETRY_WAIT", "ai_busy")
    assert git.pulls == []


def test_pinning_and_ai_pull_requests_live_side_by_side(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD + CHECKOUT})
    work(gemini)

    pin, ai = sorted(git.pulls, key=lambda pull: pull.branch.split("/")[1] != "unpinned-action")
    assert pin.branch == branch_for(PATH) and ai.branch == branch_for(PATH, "script-injection")
    assert "no AI was used" in pin.body and "An AI (Google Gemini" in ai.body
    assert len(gemini.questions) == 1

    # Merging the pinning one changes the file. The next push updates the AI one, from the saved
    # answer: the step is the same, so the question is the same, and nothing new is sent.
    git.merge(pin)
    _push(git, website, {"README.md": "y"})
    work(gemini)
    assert len(gemini.questions) == 1
    assert len(git.pulls) == 2 and ai.state == "open"
    assert _ai_jobs(sql)[-1]["result"] == {
        "outcome": "updated",
        "pull_request": ai.number,
        "reasons": [],
        "ai_calls": 0,
    }
    _, after = git.changed_by(ai)[PATH]
    assert "TITLE: ${{ github.event.issue.title }}" in (after or "")
    assert "actions/checkout@" + "4" * 40 in (after or "")  # the merged pin is kept


def test_nothing_secret_reaches_the_made_up_gemini(
    work: Work, git: GitGitHub, website: str, sql: Sql, address_of: Callable[[str], str]
) -> None:
    gemini = MadeUpGemini([GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    sent = gemini.sent
    for private in (
        "ghs_",
        "PRIVATE KEY",
        "made-up-password",
        "octo/app",
        "triage.yml",
        "Issue triage",
    ):
        assert private not in sent
    # The answers are kept in the database, without anything secret either.
    saved = str(sql("SELECT * FROM ai_answers"))
    for private in ("ghs_", "PRIVATE KEY", "made-up-password", "octo/app"):
        assert private not in saved


# All three kinds of problems

EXAMPLES = Path(__file__).parents[1] / "examples"


def _bad(name: str) -> str:
    return (EXAMPLES / name).read_text(encoding="utf-8")


CI, RELEASE, REPORT = (f"{FOLDER}/{name}.yml" for name in ("ci", "release", "report"))
WEAK: dict[str, str | None] = {
    CI: _bad("excessive-permissions/no-permissions/bad/.github/workflows/ci.yml"),
    RELEASE: _bad("excessive-permissions/release-job-write-all/bad/.github/workflows/release.yml"),
    REPORT: _bad("unsafe-artifact-transfer/report-into-workspace/bad/.github/workflows/report.yml"),
}
NEW_REPORT = (
    'bash scripts/comment.sh "$(cat "$RUNNER_TEMP/report/pr-number.txt")"'
    ' "$RUNNER_TEMP/report/report.txt"'
)


class Knows(MadeUpGemini):
    """Answers by what is asked, because the jobs come in no fixed order."""

    def __call__(self, fields: Any) -> Any:
        prompt = fields["prompt"]
        if "Repair the download" in prompt:
            scripts = [{"step": 3, "run": NEW_REPORT}]
            self.answers = [json.dumps({"folder": "${{ runner.temp }}/report", "scripts": scripts})]
        else:
            level = "write" if "gh release create" in prompt else "read"
            self.answers = [json.dumps({"permissions": {"contents": level}})]
        return super().__call__(fields)


def test_one_push_leads_to_one_pull_request_for_each_weak_file(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = Knows()
    _push(git, website, WEAK)
    work(gemini)

    permissions, artifact = "excessive-permissions", "unsafe-artifact-transfer"
    pulls = {pull.branch: pull for pull in git.pulls}
    assert set(pulls) == {
        branch_for(CI, permissions),
        branch_for(RELEASE, permissions),
        branch_for(REPORT, artifact),
    }
    assert len(gemini.questions) == 3
    ci = pulls[branch_for(CI, permissions)]
    assert ci.title == "Give the workflow's token only what it needs in ci.yml"
    assert "**Reading can't prove that these permissions are enough.**" in ci.body
    assert "**Nothing here allows writing.**" in ci.body
    release = pulls[branch_for(RELEASE, permissions)]
    assert "**`contents: write`** lets the job change the code" in release.body
    report = pulls[branch_for(REPORT, artifact)]
    assert "What is in the files still comes from a stranger" in report.body
    assert "Nobody can prove that every use of the files was found" in report.body
    # Each pull request changes its own file and nothing else.
    for path, pull in ((CI, ci), (RELEASE, release), (REPORT, report)):
        assert list(git.changed_by(pull)) == [path]
        assert "[skip ci]" in git.history.commits[pull.head].message
    assert all(job["result"]["ai_calls"] == 1 for job in _ai_jobs(sql))

    # Closed means no, for each kind. The next push asks nothing.
    for pull in git.pulls:
        pull.state = "closed"
    _push(git, website, {"README.md": "y"})
    work(gemini)
    assert len(gemini.questions) == 3 and len(git.pulls) == 3


def test_one_kind_can_be_switched_off(work: Work, git: GitGitHub, website: str, sql: Sql) -> None:
    gemini = Knows()
    _push(git, website, WEAK)
    work(gemini, ai=frozenset({"unsafe-artifact-transfer"}))
    [pull] = git.pulls
    assert pull.branch == branch_for(REPORT, "unsafe-artifact-transfer")
    assert len(gemini.questions) == 1
    off = [job["result"] for job in _ai_jobs(sql) if job["result"]["outcome"] == "switched_off"]
    assert [job["reasons"] for job in off] == [["AI_REPAIRS doesn't name it"]] * 2


# Google is busy


def test_when_google_stays_busy_the_job_waits_longer_and_then_gives_up(
    work: Work, git: GitGitHub, website: str, sql: Sql, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO")
    gemini = MadeUpGemini([LLMUnreachable("Gemini answered 503: secret words", 503)] * 4)
    _push(git, website, {PATH: BAD})
    before = datetime.now(UTC)
    work(gemini)
    [job] = _ai_jobs(sql)
    assert (job["status"], job["code"]) == ("RETRY_WAIT", "ai_unreachable")

    for calls, wait in ((2, timedelta(minutes=30)), (3, timedelta(hours=3))):
        _its_time_has_come(sql)
        work(gemini)
        assert len(gemini.questions) == calls
        *_, now, later = _ai_jobs(sql)
        assert now["status"] == "SUCCEEDED"
        assert now["result"]["outcome"] == "waiting_for_google"
        assert now["result"]["reasons"][0] == "Google answered 503"
        assert now["result"]["ai_calls"] == 1
        assert later["status"] == "SCHEDULED" and later["payload"]["waited"] == calls - 1
        assert before + wait <= later["scheduled_at"] <= datetime.now(UTC) + wait

    _its_time_has_come(sql)
    work(gemini)
    assert len(gemini.questions) == 4 and git.pulls == []
    jobs = _ai_jobs(sql)
    assert len(jobs) == 3 and jobs[-1]["result"]["outcome"] == "google_was_busy"
    assert "Google answered 503" in caplog.text and "secret words" not in caplog.text


def test_a_waiting_job_goes_on_when_google_is_back(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = MadeUpGemini([LLMBusy("x", 429), LLMBusy("x", 429), GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    for _ in range(3):
        work(gemini)
        _its_time_has_come(sql)
    assert len(git.pulls) == 1
    assert _ai_jobs(sql)[-1]["result"]["outcome"] == "opened"


def test_a_waiting_job_stops_if_there_was_a_newer_push(
    work: Work, git: GitGitHub, website: str, sql: Sql
) -> None:
    gemini = MadeUpGemini([LLMBusy("x", 429), LLMBusy("x", 429), GOOD_ANSWER])
    _push(git, website, {PATH: BAD})
    work(gemini)
    _its_time_has_come(sql)
    work(gemini)
    _push(git, website, {"README.md": "y"})
    _its_time_has_come(sql)
    work(gemini)
    outcomes = [job["result"]["outcome"] for job in _ai_jobs(sql)]
    assert sorted(outcomes) == ["newer_push", "opened", "waiting_for_google"]
    assert len(gemini.questions) == 3 and len(git.pulls) == 1


@pytest.mark.parametrize("waited", [-1, 3, "1", True, None])
def test_a_strange_number_of_waits_is_refused(waited: Any, app: GitHubApp) -> None:
    payload = {
        "project": "octo/app",
        "commit": "a" * 40,
        "problem": "script-injection",
        "file": PATH,
        "waited": waited,
    }
    with pytest.raises(TaskError) as caught:
        asyncio.run(worker.repair(payload, 1, app=app, repairs=worker.Repairs(HERE, "")))
    assert caught.value.code == "invalid_payload"


# The key


def test_the_key_comes_from_its_file_and_is_never_shown(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key = "made-up-gemini-key-" + "x" * 20
    (tmp_path / "gemini-key").write_text(key + "\n", encoding="utf-8")

    sender = worker.gemini({"GEMINI_KEY_FILE": str(tmp_path / "gemini-key")})

    assert sender is not None and key not in repr(sender)
    assert worker.gemini({"GEMINI_API_KEY": key}) is not None
    assert worker.gemini({}) is None
    assert worker.gemini({"GEMINI_API_KEY": "  "}) is None
    assert worker.gemini({"GEMINI_KEY_FILE": str(tmp_path / "missing")}) is None
    assert "can't be read from GEMINI_KEY_FILE" in caplog.text
    assert key not in caplog.text and str(tmp_path) not in caplog.text
