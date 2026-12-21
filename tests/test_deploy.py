"""The deploys, with a made-up Azure and a made-up website. Nothing here reaches the internet."""

import json
import re
import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

ROOT = Path(__file__).parents[1]
TOOL = runpy.run_path(str(ROOT / "tools" / "deploy.py"))
AzureError, Refused = TOOL["AzureError"], TOOL["Refused"]

OLD, NEW, OLDER = "workflow-fixer--cold", "workflow-fixer--cnew-1-1", "workflow-fixer--colder"
PUBLIC = "workflow-fixer.example"
GOOD = {"workflows": [{"findings": [{"rule_id": "unpinned-action"}]}], "errors": []}
SETUP, WORKER, LOOKOUT = (f"workflow-fixer-{name}" for name in ("setup", "worker", "lookout"))
LIMIT = {"workflows": [], "errors": ["GitHub's limit is used up"]}


class MadeUpAzure:
    """Remembers the split of visitors and the versions, and how the visitors' shares changed."""

    def __init__(self) -> None:
        self.mode = "Multiple"
        self.traffic: list[dict[str, Any]] = [{"revisionName": OLD, "weight": 100}]
        self.active = {OLD: True, OLDER: True}
        self.splits: list[dict[str, int]] = []
        self.sent: list[dict[str, Any]] = []
        self.now = 0.0
        self.questions = 0
        # What can go wrong
        self.state = "Provisioned"
        self.busy = 0  # so many changes are refused first
        self.late: tuple[float, dict[str, int]] | None = None  # arrives at this time
        self.newest_gets_everyone = False
        self.split_is_broken = False
        self.health: Callable[[str], int] = lambda version: 200
        self.scan: Callable[[str], tuple[int, Any]] = lambda project: (200, GOOD)
        self.answers_as: str | None = None
        # The bot. `steps` remembers everything in its order, for the jobs and the website.
        self.bot = True
        self.jobs = {SETUP: "old", WORKER: "old", LOOKOUT: "old"}
        self.runs: dict[str, list[str]] = {SETUP: [], WORKER: ["Failed"], LOOKOUT: []}
        self.run_ends_with = {SETUP: "Succeeded", WORKER: "Succeeded", LOOKOUT: "Succeeded"}
        self.paused: set[str] = set()
        self.busy_jobs = 0
        self.start_says_its_name = True
        self.unsigned = 403
        self.database = 200
        self.steps: list[str] = []

    def ask_job(self, method: str, path: str, body: Any) -> Any:
        _, job, *rest = path.split("/")
        if method == "patch":
            if self.busy_jobs:
                self.busy_jobs -= 1
                raise AzureError("another operation is in progress")
            [container] = body["properties"]["template"]["containers"]
            assert container["env"] == ["kept"]
            assert body["properties"]["template"]["volumes"] == ["kept"]
            self.jobs[job] = container["image"]
            self.steps.append(f"{job} {container['image']}")
            return None
        if method == "post":
            assert rest == ["start"]
            assert job not in self.paused
            self.steps.append(f"run {job}")
            self.runs[job].append(self.run_ends_with[job])
            return {"name": f"run-{len(self.runs[job]) - 1}"} if self.start_says_its_name else None
        if rest == ["executions"]:
            runs = enumerate(self.runs[job])
            return {"value": [{"name": f"run-{n}", "properties": {"status": s}} for n, s in runs]}
        container = {"name": job, "image": self.jobs[job], "env": ["kept"]}
        return {
            "properties": {
                "provisioningState": "Succeeded",
                "runningState": "Suspended" if job in self.paused else "Ready",
                "template": {"containers": [container], "volumes": ["kept"]},
            }
        }

    def ask(self, method: str, path: str, body: Any) -> Any:
        if method == "patch":
            return self._change(body["properties"])
        if self.late and self.now > self.late[0]:
            (_, split), self.late = self.late, None
            self.traffic = [{"revisionName": name, "weight": split[name]} for name in split]
        if method == "post":
            _, _, name, action = path.split("/")
            if action == "activate":
                self.active[name] = True
                return None
            assert action == "deactivate"
            assert name not in self.split(), "a version with visitors was switched off"
            self.active[name] = False
            return None
        if path == "":
            ingress = {"fqdn": PUBLIC, "traffic": self.traffic}
            return {
                "properties": {
                    "provisioningState": "Succeeded",
                    "configuration": {"activeRevisionsMode": self.mode, "ingress": ingress},
                    "template": {
                        "revisionSuffix": None,
                        "containers": [
                            {"name": "website", "image": "old", "env": self._settings()}
                        ],
                        "scale": {"maxReplicas": 1},
                    },
                }
            }
        if path == "/revisions":
            return {"value": [self._version(name) for name in self.active]}
        name = path.removeprefix("/revisions/")
        if name not in self.active:
            raise AzureError("not found")
        return self._version(name)

    def _settings(self) -> list[dict[str, str]]:
        return [{"name": "WORKFLOW_FIXER_WEBHOOK_SECRET", "secretRef": "x"}] if self.bot else []

    def _change(self, change: dict[str, Any]) -> None:
        if "template" in change:
            self.sent.append(change["template"])
            self.steps.append("website")
            self.active[NEW] = True
            if self.newest_gets_everyone:
                self.traffic = [{"revisionName": NEW, "weight": 100}]
            return
        if self.busy:
            self.busy -= 1
            raise AzureError("another operation is in progress")
        self.traffic = change["configuration"]["ingress"]["traffic"]
        self.splits.append(self.split())
        self.steps.append(f"visitors {self.split()}")

    def _version(self, name: str) -> dict[str, Any]:
        state = self.state if name == NEW else "Provisioned"
        return {
            "name": name,
            "properties": {
                "active": self.active[name],
                "fqdn": f"{name}.example",
                "provisioningState": state,
                "template": {"containers": [{"image": "old" if name == OLD else "image"}]},
            },
        }

    def split(self) -> dict[str, int]:
        return {part["revisionName"]: part["weight"] for part in self.traffic}

    def fetch(self, address: str, message: bytes | None) -> tuple[int, bytes]:
        parts = urlsplit(address)
        host = str(parts.hostname)
        if host == PUBLIC:  # every tenth visitor, as with 10%
            self.questions += 1
            split = self.split()
            lucky = NEW in split and self.questions % 10 == 0 and not self.split_is_broken
            version = NEW if split.get(NEW) == 100 or lucky else OLD
        else:
            version = host.removesuffix(".example")
        if parts.path == "/github":
            assert version == NEW, "the bot was asked at the wrong address"
            return (self.unsigned if message is not None else self.database), b""
        assert message is None
        if parts.path == "/health":
            status = self.health(version)
            named = {"status": "ok", "version": self.answers_as or version}
            return status, json.dumps(named).encode() if status == 200 else b"<html>Azure</html>"
        status, report = self.scan(parse_qs(parts.query)["project"][0])
        return status, report if isinstance(report, bytes) else json.dumps(report).encode()

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def clock(self) -> float:
        self.now += 0.01
        return self.now


@pytest.fixture
def azure() -> MadeUpAzure:
    return MadeUpAzure()


@pytest.fixture
def deploy(azure: MadeUpAzure) -> Any:
    return TOOL["Deploy"](
        azure.ask,
        azure.ask_job,
        azure.fetch,
        lambda version: f"log of {version}\n::add-mask::trick",
        sleep=azure.sleep,
        clock=azure.clock,
    )


def test_a_good_version_gets_the_visitors_step_by_step(deploy: Any, azure: MadeUpAzure) -> None:
    assert deploy.go("registry/workflow-fixer:abc", NEW, OLD)

    assert azure.splits == [{OLD: 90, NEW: 10}, {NEW: 100}]
    # The version before stays, so that going back is easy. The one before that doesn't.
    assert azure.active == {OLD: True, NEW: True, OLDER: False}


def test_only_the_image_changes_and_the_settings_stay(deploy: Any, azure: MadeUpAzure) -> None:
    deploy.go("registry/workflow-fixer:abc", NEW, OLD)

    assert azure.sent == [
        {
            "revisionSuffix": "cnew-1-1",
            "containers": [
                {
                    "name": "website",
                    "image": "registry/workflow-fixer:abc",
                    "env": [{"name": "WORKFLOW_FIXER_WEBHOOK_SECRET", "secretRef": "x"}],
                }
            ],
            "scale": {"maxReplicas": 1},
        }
    ]


def _refused(deploy: Any, azure: MadeUpAzure) -> None:
    assert not deploy.go("image", NEW, OLD)
    assert azure.split() == {OLD: 100}
    assert azure.active[OLD]
    assert not azure.active.get(NEW)
    assert (azure.jobs[WORKER], azure.jobs[LOOKOUT]) == ("old", "old")


def test_a_version_that_cannot_start_never_gets_a_visitor(
    deploy: Any, azure: MadeUpAzure, capsys: pytest.CaptureFixture[str]
) -> None:
    azure.health = lambda version: 0 if version == NEW else 200
    _refused(deploy, azure)
    assert azure.splits == []
    assert 180 < azure.now < 300

    printed = capsys.readouterr().out
    assert "didn't start" in printed
    assert f"log of {NEW}" in printed
    # GitHub obeys lines that begin with "::", and a log can contain a stranger's text.
    assert not re.search(r"^\s*::add-mask", printed, re.MULTILINE)


def test_azure_says_that_it_failed_so_nobody_waits(deploy: Any, azure: MadeUpAzure) -> None:
    azure.state = "Failed"
    _refused(deploy, azure)
    assert azure.now < 60


def test_another_version_at_its_address_is_refused(deploy: Any, azure: MadeUpAzure) -> None:
    azure.answers_as = OLD
    _refused(deploy, azure)
    assert azure.splits == []


@pytest.mark.parametrize(
    ("status", "report"),
    [
        (500, b"Internal Server Error"),
        (502, b"<html>Azure's proxy: the website is gone</html>"),
        (503, b"upstream connect error"),
        (200, b"not json"),
        (200, b"[]"),
        (200, {"workflows": [], "errors": []}),
        (200, {"workflows": [{"findings": []}], "errors": []}),
        (200, GOOD | {"errors": ["one file was broken"]}),
        (404, {"workflows": [], "errors": ["no such project"]}),
    ],
)
def test_a_bad_scan_is_refused_at_once(
    deploy: Any, azure: MadeUpAzure, status: int, report: Any
) -> None:
    azure.scan = lambda project: (status, report)
    _refused(deploy, azure)
    assert azure.splits == []
    assert azure.now < 60


@pytest.mark.parametrize("status", [429, 502, 503])
def test_githubs_limit_is_not_a_passed_test(
    deploy: Any, azure: MadeUpAzure, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    azure.scan = lambda project: (status, LIMIT)
    _refused(deploy, azure)
    assert azure.splits == []
    assert 240 < azure.now < 360
    printed = capsys.readouterr().out
    assert "couldn't be tested" in printed
    assert "was refused" not in printed


def test_after_a_short_limit_the_deploy_goes_on(deploy: Any, azure: MadeUpAzure) -> None:
    answers = [(503, LIMIT), (503, LIMIT)]
    azure.scan = lambda project: answers.pop() if answers else (200, GOOD)
    assert deploy.go("image", NEW, OLD)


def test_going_back_from_ten_percent(deploy: Any, azure: MadeUpAzure) -> None:
    azure.scan = lambda project: (200, GOOD) if project == TOOL["FIRST_PROJECT"] else (500, b"")
    _refused(deploy, azure)
    assert azure.splits == [{OLD: 90, NEW: 10}, {OLD: 100}]


def test_one_bad_public_answer_is_enough(deploy: Any, azure: MadeUpAzure) -> None:
    azure.health = lambda version: 500 if version == NEW and NEW in azure.split() else 200
    _refused(deploy, azure)
    assert azure.splits == [{OLD: 90, NEW: 10}, {OLD: 100}]


def test_the_new_version_must_really_answer_in_public(deploy: Any, azure: MadeUpAzure) -> None:
    azure.split_is_broken = True
    _refused(deploy, azure)
    assert azure.splits == [{OLD: 90, NEW: 10}, {OLD: 100}]


def test_going_back_from_a_hundred_percent(deploy: Any, azure: MadeUpAzure) -> None:
    azure.health = lambda version: 500 if azure.split() == {NEW: 100} else 200
    _refused(deploy, azure)
    assert azure.splits == [{OLD: 90, NEW: 10}, {NEW: 100}, {OLD: 100}]


def test_a_new_version_with_visitors_before_the_tests_is_refused(
    deploy: Any, azure: MadeUpAzure
) -> None:
    azure.newest_gets_everyone = True
    _refused(deploy, azure)


def test_going_back_is_tried_again_while_azure_is_busy(deploy: Any, azure: MadeUpAzure) -> None:
    azure.traffic = [{"revisionName": OLD, "weight": 90}, {"revisionName": NEW, "weight": 10}]
    azure.active[NEW] = True
    azure.busy = 5
    deploy.back(NEW, OLD)
    assert azure.split() == {OLD: 100}
    deploy.back(NEW, OLD)  # a second time changes nothing
    assert azure.splits == [{OLD: 100}]


def test_a_last_change_of_a_stopped_deploy_does_not_win(deploy: Any, azure: MadeUpAzure) -> None:
    """This really happened: the website answered 404 for half a minute."""
    azure.traffic = [{"revisionName": OLD, "weight": 90}, {"revisionName": NEW, "weight": 10}]
    azure.active[NEW] = True
    azure.late = (10, {NEW: 100})
    deploy.back(NEW, OLD)
    assert azure.late is None
    assert azure.split() == {OLD: 100}
    assert not azure.active[NEW]


def test_visitors_on_a_switched_off_version_are_rescued(deploy: Any, azure: MadeUpAzure) -> None:
    azure.active[OLD] = False
    assert deploy.before() == OLD
    assert azure.active[OLD]


def test_if_going_back_fails_nobody_says_that_it_worked(deploy: Any, azure: MadeUpAzure) -> None:
    azure.traffic = [{"revisionName": OLD, "weight": 90}, {"revisionName": NEW, "weight": 10}]
    azure.busy = 1_000_000
    with pytest.raises(AzureError):
        deploy.back(NEW, OLD)
    with pytest.raises(AzureError):
        deploy.before()


def test_a_silent_public_address_is_reported(deploy: Any, azure: MadeUpAzure) -> None:
    azure.health = lambda version: 503
    with pytest.raises(Refused, match="doesn't answer"):
        deploy.back(NEW, OLD)


def test_before(deploy: Any, azure: MadeUpAzure) -> None:
    assert deploy.before() == OLD
    assert azure.splits == []

    azure.traffic = [{"revisionName": OLD, "weight": 90}, {"revisionName": NEW, "weight": 10}]
    assert deploy.before() == OLD
    assert azure.splits == [{OLD: 100}]


def test_an_unsafe_setup_is_noticed_before_the_deploy(deploy: Any, azure: MadeUpAzure) -> None:
    azure.mode = "Single"
    with pytest.raises(Refused, match="Multiple"):
        deploy.before()
    azure.mode = "Multiple"
    azure.traffic = [{"latestRevision": True, "weight": 100}]
    with pytest.raises(Refused, match="newest version"):
        deploy.before()


def test_the_log_has_both_halves_but_never_the_pass() -> None:
    def ask(method: str, path: str, body: Any) -> Any:
        container = {"logStreamEndpoint": "https://log", "runningState": "Waiting"}
        return {
            "/getAuthToken": {"properties": {"token": "the-pass"}},
            f"/revisions/{NEW}/replicas": {"value": [{"properties": {"containers": [container]}}]},
            "": {"properties": {"eventStreamEndpoint": "https://events"}},
        }[path]

    def read(address: str, access: str) -> str:
        assert access == "the-pass"
        if address.startswith("https://log?"):
            return "RuntimeError: broken"
        mine = {"RevisionName": NEW, "Reason": "BackOff", "Msg": "it crashed"}
        return json.dumps(mine) + "\n" + json.dumps(mine | {"RevisionName": OLD, "Msg": "old"})

    log = TOOL["read_azure_log"](NEW, ask, read)
    assert "RuntimeError: broken" in log
    assert "BackOff: it crashed" in log
    assert "old" not in log
    assert "the-pass" not in log


def test_a_missing_log_does_not_stop_the_way_back() -> None:
    def ask(method: str, path: str, body: Any) -> Any:
        raise AzureError("not allowed")

    assert "not allowed" in TOOL["read_azure_log"](NEW, ask)


def test_the_workflow_only_deploys_from_main() -> None:
    text = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(text)
    assert workflow[True] == {"push": {"branches": ["main"]}, "workflow_dispatch": None}  # on:
    assert workflow["concurrency"] == {"group": "deploy", "cancel-in-progress": False}
    assert workflow["permissions"] == {"contents": "read"}

    checks, job = workflow["jobs"]["checks"], workflow["jobs"]["deploy"]
    assert "permissions" not in checks
    assert job["permissions"] == {"contents": "read", "id-token": "write"}
    assert job["needs"] == "checks"
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert "environment" not in job  # it would change the name that Azure trusts
    assert "terraform" not in json.dumps(job).lower()
    # Only names, hidden from the public log. A password or a key has no place here.
    assert sorted(re.findall(r"secrets\b[^\s}]*", text)) == [
        "secrets.AZURE_CLIENT_ID",
        "secrets.AZURE_REGISTRY",
        "secrets.AZURE_SUBSCRIPTION_ID",
        "secrets.AZURE_TENANT_ID",
    ]
    [go] = [step["run"] for step in job["steps"] if step.get("id") == "go"]
    assert go.startswith("exec ")  # otherwise "Cancel" doesn't reach it

    called = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    assert set(called[True]) == {"pull_request", "workflow_call"}
    assert "id-token" not in json.dumps(called)


def test_if_azure_stops_answering_in_the_middle_it_goes_back(
    deploy: Any, azure: MadeUpAzure
) -> None:
    def scan(project: str) -> tuple[int, Any]:
        if project == TOOL["SECOND_PROJECT"]:
            raise AzureError("the sign-in has run out")
        return 200, GOOD

    azure.scan = scan
    _refused(deploy, azure)
    assert azure.splits == [{OLD: 90, NEW: 10}, {OLD: 100}]


def test_a_bad_public_answer_counts_whoever_gave_it(deploy: Any, azure: MadeUpAzure) -> None:
    azure.health = lambda version: 503 if version == OLD and azure.questions == 5 else 200
    _refused(deploy, azure)


def test_a_good_version_stays_even_if_tidying_up_fails(
    azure: MadeUpAzure, capsys: pytest.CaptureFixture[str]
) -> None:
    def ask(method: str, path: str, body: Any) -> Any:
        if method == "post":
            raise AzureError("not now")
        return azure.ask(method, path, body)

    deploy = TOOL["Deploy"](
        ask, azure.ask_job, azure.fetch, str, sleep=azure.sleep, clock=azure.clock
    )
    assert deploy.go("image", NEW, OLD)
    assert azure.split() == {NEW: 100}
    assert "::warning::" in capsys.readouterr().out


# The bot's jobs


def test_first_the_database_then_the_worker_then_whoever_saves_jobs(
    deploy: Any, azure: MadeUpAzure
) -> None:
    assert deploy.go("image", NEW, OLD)
    assert azure.steps == [
        f"{SETUP} image",
        f"run {SETUP}",
        f"{WORKER} image",
        f"run {WORKER}",
        f"{LOOKOUT} image",
        f"run {LOOKOUT}",
        "website",
        f"visitors {{'{OLD}': 90, '{NEW}': 10}}",
        f"visitors {{'{NEW}': 100}}",
    ]


@pytest.mark.parametrize("job", [SETUP, WORKER, LOOKOUT])
@pytest.mark.parametrize("state", ["Failed", "Stopped", "Degraded"])
def test_a_job_that_fails_stops_the_deploy_before_the_website(
    deploy: Any, azure: MadeUpAzure, job: str, state: str
) -> None:
    azure.run_ends_with[job] = state
    _refused(deploy, azure)
    assert "website" not in azure.steps
    assert azure.splits == []
    if job == SETUP:
        assert f"{WORKER} image" not in azure.steps


def test_a_refused_website_takes_the_worker_back_last(deploy: Any, azure: MadeUpAzure) -> None:
    azure.scan = lambda project: (200, GOOD) if project == TOOL["FIRST_PROJECT"] else (500, b"")
    _refused(deploy, azure)
    visitors = f"visitors {{'{OLD}': 100}}"
    assert azure.steps[-3:] == [visitors, f"{LOOKOUT} old", f"{WORKER} old"]
    assert azure.jobs[SETUP] == "image"  # the tables aren't undone


def test_a_stopped_deploy_takes_the_jobs_back_too(deploy: Any, azure: MadeUpAzure) -> None:
    azure.jobs[WORKER] = "image"
    deploy.back(NEW, OLD)
    assert azure.steps == [f"{WORKER} old"]  # the lookout was still the old one
    deploy.back(NEW, OLD)
    assert azure.steps == [f"{WORKER} old"]


def test_a_job_is_changed_again_while_azure_is_busy(deploy: Any, azure: MadeUpAzure) -> None:
    azure.busy_jobs = 3
    assert deploy.go("image", NEW, OLD)
    azure.busy_jobs = 1_000_000
    with pytest.raises(AzureError, match="couldn't be changed: another operation"):
        deploy._change_job(WORKER, "newer")


def test_an_old_failed_run_is_not_taken_for_the_new_one(deploy: Any, azure: MadeUpAzure) -> None:
    azure.start_says_its_name = False
    assert deploy.go("image", NEW, OLD)


def test_a_run_without_an_end_is_not_a_passed_test(
    deploy: Any, azure: MadeUpAzure, capsys: pytest.CaptureFixture[str]
) -> None:
    azure.run_ends_with[WORKER] = "Running"
    _refused(deploy, azure)
    assert "couldn't be tested" in capsys.readouterr().out
    assert 600 < azure.now < 750


def test_a_paused_job_gets_the_new_version_but_is_not_started(
    deploy: Any, azure: MadeUpAzure, capsys: pytest.CaptureFixture[str]
) -> None:
    azure.paused = {WORKER, LOOKOUT}
    assert deploy.go("image", NEW, OLD)
    assert azure.jobs[WORKER] == "image"
    assert f"run {WORKER}" not in azure.steps
    assert f"::warning::{WORKER} is paused" in capsys.readouterr().out


@pytest.mark.parametrize("status", [404, 200, 500, 0])
def test_a_version_with_the_bot_off_is_refused(
    deploy: Any, azure: MadeUpAzure, status: int
) -> None:
    azure.unsigned = status
    _refused(deploy, azure)
    assert azure.splits == []


def test_a_version_that_cannot_use_the_database_is_refused(
    deploy: Any, azure: MadeUpAzure, capsys: pytest.CaptureFixture[str]
) -> None:
    azure.database = 503
    _refused(deploy, azure)
    assert azure.splits == []
    assert "can't use the database" in capsys.readouterr().out


def test_without_the_bot_only_the_website_changes(deploy: Any, azure: MadeUpAzure) -> None:
    azure.bot = False
    azure.unsigned = 404
    assert deploy.go("image", NEW, OLD)
    assert azure.jobs == {SETUP: "old", WORKER: "old", LOOKOUT: "old"}

    azure.unsigned = 403  # somebody switched it on by mistake
    azure.traffic = [{"revisionName": OLD, "weight": 100}]
    assert not deploy.go("image", NEW, OLD)
