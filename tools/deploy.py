"""Brings a new version online: first the bot's jobs, then the website, step by step. If a test
fails, everything goes back.

    python tools/deploy.py before                       which version has the visitors now?
    python tools/deploy.py go <image> <new> <before>    jobs, then 0%, test, 10%, test, 100%, test
    python tools/deploy.py back <new> <before>          100% and the jobs back to the version before

<new> and <before> are names of versions, for example workflow-fixer--c4d83ba0-12-1.
.github/workflows/deploy.yml calls this. It only needs Python and `az`, so no downloaded package
runs where the sign-in to Azure is possible.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

APP = "workflow-fixer"  # the container app and its resource group have the same name
GROUP_PATH = (  # `az` puts in the subscription itself
    f"/subscriptions/{{subscriptionId}}/resourceGroups/{APP}/providers/Microsoft.App"
)
APP_PATH = f"{GROUP_PATH}/containerApps/{APP}"
JOBS_PATH = f"{GROUP_PATH}/jobs"
API_VERSION = "2026-07-01"

# The bot's jobs. The setup changes the database, so it comes first. It is never undone: an older
# version must also work with the newer tables.
SETUP = f"{APP}-setup"
# In this order forwards, and in the other order back. A worker fails a kind of job that it doesn't
# know for good. So it must never be older than the lookout and the website, which save the jobs.
WORKER_THEN_LOOKOUT = (f"{APP}-worker", f"{APP}-lookout")
# The website has this setting exactly when the bot is switched on.
BOT_SETTING = "WORKFLOW_FIXER_WEBHOOK_SECRET"

# Both are archived at GitHub, so their workflows never change. Two, because the website would
# answer a second question about the same project from memory.
FIRST_PROJECT = "actions/create-release"
SECOND_PROJECT = "actions/upload-release-asset"
EXPECTED_RULE = "unpinned-action"

START_SECONDS = 180  # waking up took 26 seconds once
CHANGE_SECONDS = 300
JOB_SECONDS = 600
QUIET_CHECKS = 8  # every 3 seconds
SCAN_TRIES = 10
SCAN_PAUSE = 30
LAST_LINES = "follow=false&tailLines=100"

Ask = Callable[[str, str, Any], Any]
Fetch = Callable[[str, bytes | None], tuple[int, bytes]]
Read = Callable[[str, str], str]


class AzureError(Exception):
    """Azure said no, or didn't answer."""


class Refused(Exception):
    """The new version must not stay."""


class NotProven(Refused):
    """Nothing is known to be wrong, but a test couldn't be done. That never counts as passed."""


class Deploy:
    """Everything it gets can be replaced, so tests need no Azure. `ask` is for the website's app,
    `ask_job` for the bot's jobs."""

    def __init__(
        self,
        ask: Ask,
        ask_job: Ask,
        fetch: Fetch,
        read_log: Callable[[str], str],
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ask = ask
        self._ask_job = ask_job
        self._fetch = fetch
        self._read_log = read_log
        self._sleep = sleep
        self._clock = clock

    # The three commands

    def before(self) -> str:
        """The version with the visitors. If an earlier deploy stopped halfway, tidy that up."""
        app = self._ask("get", "", None)["properties"]
        if app["configuration"]["activeRevisionsMode"] != "Multiple":
            raise Refused("The app isn't in the mode Multiple, so it can't test a version first.")
        split = _visitors(app)
        most = max(split, key=lambda name: split[name])
        if split != {most: 100}:
            _say(f"An earlier deploy stopped halfway: {split}. Back to {most}.")
            self._give_visitors({most: 100})
        if all(version["name"] != most for version in self._active_versions()):
            # Azure accepts visitors for a version that is switched off. They only get a 404.
            _say(f"::warning::{most} has the visitors but was switched off. Switch it on.")
            self._ask("post", f"/revisions/{most}/activate", None)
        return most

    def go(self, image: str, new: str, before: str) -> bool:
        """True if the new version has all the visitors now, False if the old one has."""
        try:
            bot = self._bot_is_on()
            if bot:
                for job in (SETUP, *WORKER_THEN_LOOKOUT):
                    self._change_job(job, image)
                    self._run_job(job)
            self._start(image, new, before)
            self._wait_for_start(new)
            self._test_bot(new, on=bot)
            self._scan(new, FIRST_PROJECT)
            self._give_visitors({before: 90, new: 10})
            self._scan(new, SECOND_PROJECT)
            self._test_public_address(new)
            self._give_visitors({new: 100})
            self._test_public_address(new, only_new=True)
        except (Refused, AzureError) as problem:
            kind = "couldn't be tested" if isinstance(problem, NotProven) else "was refused"
            _say(f"::error::{new} {kind}: {_one_line(problem)}")
            self.back(new, before, show_log=True)
            return False
        self._switch_off_all_except(new, before)
        _say(f"{new} is online. {before} sleeps at 0%, so going back is one command.")
        return True

    def back(self, new: str, before: str, *, show_log: bool = False) -> None:
        """Safe to call twice: the workflow does it again after a deploy that was stopped."""
        # First the visitors, then everything else.
        self._give_back_for_good({before: 100})
        _say(f"{before} has 100%.")
        if show_log:
            # Azure's log only exists while a copy is running, so now or never.
            _say(f"The log of {new}:")
            for line in self._read_log(new).splitlines():
                # Not at the start of the line: GitHub would obey a line like "::add-mask::...".
                _say(f"  | {line}")
        if any(version["name"] == new for version in self._active_versions()):
            self._switch_off(new)
        try:
            self._jobs_back(before)
        finally:
            self._wait_until_public_address_answers()

    # What Azure does for us

    def _start(self, image: str, new: str, before: str) -> None:
        template = self._ask("get", "", None)["properties"]["template"]
        [container] = template["containers"]
        _say(f"Start {new} with {image}, at 0%.")
        changed = {
            **template,
            "containers": [{**container, "image": image}],
            "revisionSuffix": new.removeprefix(f"{APP}--"),
        }
        self._ask("patch", "", {"properties": {"template": changed}})
        split = _visitors(self._ask("get", "", None)["properties"])
        if split != {before: 100}:
            raise Refused(f"The visitors moved before any test: {split}")

    def _give_visitors(self, split: dict[str, int]) -> None:
        traffic = [{"revisionName": name, "weight": weight} for name, weight in split.items()]
        change = {"properties": {"configuration": {"ingress": {"traffic": traffic}}}}
        end = self._clock() + CHANGE_SECONDS
        problem = "Azure didn't do it in time"
        while self._clock() < end:
            # Azure refuses a change while it is busy with another one. So ask again.
            try:
                self._ask("patch", "", change)
                for _ in range(10):
                    app = self._ask("get", "", None)["properties"]
                    if _visitors(app) == split and app["provisioningState"] != "InProgress":
                        _say(f"Visitors: {split}")
                        return
                    self._sleep(3)
            except AzureError as error:
                problem = str(error)
            self._sleep(5)
        raise AzureError(f"The visitors couldn't be changed to {split}: {problem}")

    def _give_back_for_good(self, split: dict[str, int]) -> None:
        """Only done when nothing has changed for a while.

        A deploy that was stopped can have sent Azure one last change. It once arrived after we had
        gone back, and all visitors landed on a version that was already switched off.
        """
        end = self._clock() + CHANGE_SECONDS
        quiet = 0
        while quiet < QUIET_CHECKS:
            if self._clock() > end:
                raise AzureError(f"The visitors don't stay at {split}")
            app = self._ask("get", "", None)["properties"]
            if _visitors(app) != split:
                self._give_visitors(split)
                quiet = 0
            elif app["provisioningState"] == "InProgress":
                quiet = 0
            else:
                quiet += 1
            self._sleep(3)

    def _active_versions(self) -> list[dict[str, Any]]:
        versions: list[dict[str, Any]] = self._ask("get", "/revisions", None)["value"]
        return [version for version in versions if version["properties"]["active"]]

    def _switch_off(self, version: str) -> None:
        _say(f"Switch off {version}.")
        self._ask("post", f"/revisions/{version}/deactivate", None)

    def _switch_off_all_except(self, new: str, before: str) -> None:
        # The new version is good and has the visitors. Tidying up must not take that back.
        try:
            for version in self._active_versions():
                if version["name"] not in {new, before}:
                    self._switch_off(version["name"])
        except AzureError as error:
            _say(f"::warning::An old version is still switched on: {_one_line(error)}")

    # The bot's jobs. They have no versions and no visitors, so a test is one real run.

    def _bot_is_on(self) -> bool:
        [container] = self._ask("get", "", None)["properties"]["template"]["containers"]
        return any(setting["name"] == BOT_SETTING for setting in container.get("env") or [])

    def _change_job(self, job: str, image: str) -> None:
        """A run that is already going keeps its old image."""
        end = self._clock() + CHANGE_SECONDS
        problem = "Azure didn't do it in time"
        sent = False
        while self._clock() < end:
            # Azure refuses a change while it is busy with another one. So ask again.
            try:
                now = self._ask_job("get", f"/{job}", None)["properties"]
                template = now["template"]
                [container] = template["containers"]
                if container["image"] == image and now["provisioningState"] == "Succeeded":
                    _say(f"{job} has {image}.")
                    return
                if container["image"] != image or not sent:
                    changed = {**template, "containers": [{**container, "image": image}]}
                    self._ask_job("patch", f"/{job}", {"properties": {"template": changed}})
                    sent = True
            except AzureError as error:
                problem = str(error)
            self._sleep(5)
        raise AzureError(f"{job} couldn't be changed: {problem}")

    def _run_job(self, job: str) -> None:
        if self._ask_job("get", f"/{job}", None)["properties"].get("runningState") == "Suspended":
            _say(f"::warning::{job} is paused, so it wasn't tested.")
            return
        known = self._runs(job)
        started = (self._ask_job("post", f"/{job}/start", None) or {}).get("name")
        end = self._clock() + JOB_SECONDS
        state = "hasn't begun"
        while self._clock() < end:
            runs = self._runs(job)
            # The timer or the database can start a run at the same moment. It has the same image.
            mine = started or next((name for name in runs if name not in known), None)
            state = runs.get(mine or "", state)
            if state == "Succeeded":
                _say(f"{job}: one run, {state}")
                return
            if state in {"Failed", "Stopped", "Degraded"}:
                # Not its log: that stays in Azure, see docs/deployment.md.
                raise Refused(f"The run {mine} of {job} ended with: {state}")
            self._sleep(5)
        raise NotProven(f"The run of {job} didn't end within {JOB_SECONDS // 60} minutes: {state}")

    def _runs(self, job: str) -> dict[str, str]:
        runs = self._ask_job("get", f"/{job}/executions", None)["value"]
        return {run["name"]: run["properties"].get("status") or "Unknown" for run in runs}

    def _jobs_back(self, before: str) -> None:
        if not self._bot_is_on():
            return
        version = self._ask("get", f"/revisions/{before}", None)["properties"]
        [container] = version["template"]["containers"]
        for job in reversed(WORKER_THEN_LOOKOUT):
            self._change_job(job, container["image"])

    # The tests

    def _wait_for_start(self, new: str) -> None:
        end = self._clock() + START_SECONDS
        seen = "Azure doesn't know it yet"
        while self._clock() < end:
            try:
                version = self._ask("get", f"/revisions/{new}", None)["properties"]
            except AzureError:  # Azure needs a moment before it knows the new name
                self._sleep(5)
                continue
            seen = ", ".join(
                f"{name}: {version[name]}"
                for name in ("provisioningState", "runningState", "healthState")
                if version.get(name)
            )
            if version.get("provisioningState") == "Failed":
                break
            status, answered = self._health(version["fqdn"])
            if status == 200:
                if answered != new:
                    raise Refused(f"/health at its own address was answered by {answered}")
                _say(f"/health at its own address: 200 from {new}")
                return
            self._sleep(5)
        raise Refused(f"It didn't start. {seen}")

    def _test_bot(self, new: str, *, on: bool) -> None:
        """The website also starts without the bot, so `/health` can't tell."""
        host = self._ask("get", f"/revisions/{new}", None)["properties"]["fqdn"]
        address = f"https://{host}/github"
        expected = 403 if on else 404
        status, _ = self._fetch(address, b"{}")
        if status != expected:
            raise Refused(f"A message without a signature gave {status} instead of {expected}")
        if not on:
            _say("The bot is off, and its address answers 404.")
            return
        for attempt in range(4):
            if attempt:
                self._sleep(35)  # the website remembers its last answer for 30 seconds
            status, _ = self._fetch(address, None)
            if status == 200:
                _say("The bot: 403 without a signature, and it reaches its database.")
                return
        raise Refused(f"The new version can't use the database, its address gave {status}")

    def _scan(self, new: str, project: str) -> None:
        host = self._ask("get", f"/revisions/{new}", None)["properties"]["fqdn"]
        address = f"https://{host}/api/scan?{urllib.parse.urlencode({'project': project})}"
        for attempt in range(SCAN_TRIES):
            if attempt:
                self._sleep(SCAN_PAUSE)
            status, body = self._fetch(address, None)
            report = _json(body)
            errors = report.get("errors")
            # Only our own website answers with such a report. A 502 from Azure's proxy means that
            # the website itself has a problem.
            if status in {429, 502, 503} and errors:
                _say(f"Scan of {project}: {status}, try again. {_one_line(errors[0])}")
                continue
            files = report.get("workflows") or []
            rules = [finding["rule_id"] for file in files for finding in file["findings"]]
            if status != 200 or errors or EXPECTED_RULE not in rules:
                raise Refused(
                    f"The scan of {project} gave {status}, {len(files)} files, {len(rules)} "
                    f"problems, errors: {errors}"
                )
            _say(f"Scan of {project}: 200, {len(files)} files, {len(rules)} problems")
            return
        raise NotProven(
            f"GitHub didn't answer the website's questions about {project}. This doesn't mean "
            "that the version is broken. Press 'Re-run' in an hour."
        )

    def _test_public_address(self, new: str, *, only_new: bool = False) -> None:
        """Every answer must be good. `only_new`: the last ten must all be from the new version."""
        address = self._public_address()
        from_new = in_a_row = 0
        for asked in range(1, 101):
            status, answered = self._health(address)
            if status != 200:
                raise Refused(f"The public address answered {status} at question {asked}")
            from_new += answered == new
            in_a_row = in_a_row + 1 if answered == new else 0
            enough = in_a_row >= 10 if only_new else (asked >= 20 and from_new > 0)
            if enough:
                _say(f"Public address: {asked} times 200, {from_new} of them from {new}")
                return
            self._sleep(0.5)
        raise Refused(f"Only {from_new} of 100 public answers came from {new}")

    def _wait_until_public_address_answers(self) -> None:
        address = self._public_address()
        for _ in range(20):
            status, answered = self._health(address)
            if status == 200:
                _say(f"The public address answers: 200 from {answered}")
                return
            self._sleep(3)
        raise Refused(f"The public address doesn't answer, the last time: {status}")

    def _public_address(self) -> str:
        app = self._ask("get", "", None)["properties"]
        return str(app["configuration"]["ingress"]["fqdn"])

    def _health(self, host: str) -> tuple[int, str | None]:
        status, body = self._fetch(f"https://{host}/health", None)
        return status, _json(body).get("version")


def _visitors(app: dict[str, Any]) -> dict[str, int]:
    """Name of the version -> percent of the visitors."""
    traffic = app["configuration"]["ingress"]["traffic"]
    if any(part.get("latestRevision") for part in traffic):
        raise Refused(
            "The visitors go to 'the newest version', so a new one would get them all at once. "
            "Give them to one version by its name first, see docs/deployment.md."
        )
    return {part["revisionName"]: part["weight"] for part in traffic if part.get("weight")}


def _json(body: bytes) -> dict[str, Any]:
    try:
        answer = json.loads(body)
    except ValueError:
        return {}
    return answer if isinstance(answer, dict) else {}


def _one_line(text: object) -> str:
    return " ".join(str(text).split())


def _say(text: str) -> None:
    print(text, flush=True)


# The real world


def ask_azure(method: str, path: str, body: Any, *, about: str = APP_PATH) -> Any:
    url = f"{about}{path}?api-version={API_VERSION}"
    command = ["rest", "--method", method, "--url", url, "--output", "json"]
    if body is None:
        answer = _az(command)
    else:
        # In a file, because Windows would change the quotation marks in a command.
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder, "body.json")
            file.write_text(json.dumps(body), encoding="utf-8")
            answer = _az([*command, "--body", f"@{file}"])
    return json.loads(answer) if answer.strip() else None


def ask_azure_job(method: str, path: str, body: Any) -> Any:
    return ask_azure(method, path, body, about=JOBS_PATH)


def read_azure_log(version: str, ask: Ask = ask_azure, read: Read | None = None) -> str:
    """What the program printed, and what Azure says about it. Going back doesn't need a log.

    `az containerapp logs show` would need one more right, to read the environment. The addresses
    and the pass below come with the app itself.
    """
    read = read or _read_with_pass
    lines = []
    try:
        access = ask("post", "/getAuthToken", None)["properties"]["token"]  # never print this
        for copy in ask("get", f"/revisions/{version}/replicas", None)["value"]:
            for container in copy["properties"]["containers"]:
                state = [container.get(name) for name in ("runningState", "runningStateDetails")]
                lines.append(f"[{state}, started again {container.get('restartCount')} times]")
                printed = read(f"{container['logStreamEndpoint']}?{LAST_LINES}", access)
                lines += printed.splitlines()
        lines.append("[what Azure says]")
        address = ask("get", "", None)["properties"]["eventStreamEndpoint"]
        for line in read(f"{address}?{LAST_LINES}", access).splitlines():
            event = _json(line.encode())
            if event.get("RevisionName") == version:
                lines.append(f"{event.get('Reason')}: {event.get('Msg')}")
    except (AzureError, OSError, KeyError, TypeError) as error:
        lines.append(f"[no more log: {type(error).__name__} {_one_line(error)[:500]}]")
    return "\n".join(lines)


def _read_with_pass(address: str, access: str) -> str:
    request = urllib.request.Request(address, headers={"Authorization": f"Bearer {access}"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        content: bytes = answer.read(200_000)
    return content.decode("utf-8", errors="replace")


def _az(command: list[str]) -> str:
    program = shutil.which("az")
    if program is None:
        raise AzureError("The program az isn't installed.")
    try:
        done = subprocess.run(
            [program, *command, "--only-show-errors"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        raise AzureError("Azure didn't answer within 2 minutes.") from None
    if done.returncode:
        raise AzureError(done.stderr.strip() or f"az stopped with {done.returncode}")
    return done.stdout


def fetch(address: str, message: bytes | None = None) -> tuple[int, bytes]:
    """Status code and content. 0 means that nobody answered. With a `message`, it is a POST."""
    try:
        with urllib.request.urlopen(address, message, timeout=60) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except OSError:
        return 0, b""


def main(arguments: list[str]) -> int:
    deploy = Deploy(ask_azure, ask_azure_job, fetch, read_azure_log)
    names = [argument for argument in arguments[1:] if argument.startswith(f"{APP}--")]
    if any(not re.fullmatch(r"[a-z0-9-]{1,60}", name) for name in names):
        raise SystemExit("That isn't the name of a version.")
    try:
        match arguments:
            case ["before"]:
                before = deploy.before()
                _say(f"{before} has the visitors.")
                if output := os.environ.get("GITHUB_OUTPUT"):  # for the workflow's next steps
                    with open(output, "a", encoding="utf-8") as file:
                        file.write(f"version={before}\n")
            case ["go", image, new, before] if [new, before] == names:
                return 0 if deploy.go(image, new, before) else 1
            case ["back", new, before] if [new, before] == names:
                deploy.back(new, before)
            case _:
                raise SystemExit(__doc__)
    except (Refused, AzureError) as problem:
        _say(f"::error::{_one_line(problem)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
