import asyncio
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from workflow_fixer.entry_points.cli import main
from workflow_fixer.github_files import (
    DownloadError,
    GitHubUnreachable,
    InvalidProject,
    NoWorkflows,
    ProjectNotFound,
    RequestLimitReached,
    TooBig,
)
from workflow_fixer.web import app as web
from workflow_fixer.web.scans import MAX_AT_ONCE, Scans
from workflow_fixer.web.visitors import Limit

EXAMPLES = Path(__file__).parents[1] / "examples"
STATIC = Path(web.__file__).parent / "static"

client = TestClient(web.app)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Every test starts with nothing counted and nothing remembered."""
    clock = Clock()
    monkeypatch.delenv(web.BEHIND_PROXY, raising=False)
    monkeypatch.setattr(
        web, "visitors", Limit(web.MAX_SCANS_PER_MINUTE, 60, max_keys=web.MAX_VISITORS, clock=clock)
    )
    monkeypatch.setattr(web, "scans", Scans(web._scan, clock=clock))
    return clock


def _download_gives(monkeypatch: pytest.MonkeyPatch, files: dict[str, str]) -> None:
    monkeypatch.setattr(web, "download_workflows", lambda project: files)


def test_the_answer_is_the_same_json_as_wg_scan(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    files = {}
    for number, example in enumerate(sorted(EXAMPLES.glob("*/*/*/.github/workflows/*.y*ml"))):
        text = example.read_text(encoding="utf-8")
        files[f".github/workflows/{number:02}.yml"] = text
        (folder / f"{number:02}.yml").write_text(text, encoding="utf-8")
    assert len(files) >= 22
    _download_gives(monkeypatch, files)
    monkeypatch.chdir(tmp_path)

    main(["scan", ".", "--format", "json"])
    answer = client.get("/api/scan", params={"project": "some/project"})

    assert answer.status_code == 200
    assert answer.headers["content-type"] == "application/json"
    assert answer.json() == json.loads(capsys.readouterr().out)


def test_one_broken_file_does_not_hide_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    good = "on: push\npermissions: write-all\njobs: {a: {steps: []}}"
    _download_gives(monkeypatch, {"bad.yml": "on: [", "good.yml": good})

    answer = client.get("/api/scan", params={"project": "some/project"})

    assert answer.status_code == 200
    report = answer.json()
    assert [workflow["path"] for workflow in report["workflows"]] == ["good.yml"]
    assert report["workflows"][0]["findings"]
    assert len(report["errors"]) == 1
    assert report["errors"][0].startswith("bad.yml: ")


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (InvalidProject, 400),
        (ProjectNotFound, 404),
        (NoWorkflows, 404),
        (TooBig, 413),
        (GitHubUnreachable, 502),
        (RequestLimitReached, 503),
    ],
)
def test_every_error_has_a_status_and_its_message(
    monkeypatch: pytest.MonkeyPatch, error: type[DownloadError], status: int
) -> None:
    def fail(project: str) -> dict[str, str]:
        raise error("what happened")

    monkeypatch.setattr(web, "download_workflows", fail)

    answer = client.get("/api/scan", params={"project": "some/project"})

    assert answer.status_code == status
    assert answer.json() == {"format_version": 1, "workflows": [], "errors": ["what happened"]}


def test_no_kind_of_download_error_is_forgotten() -> None:
    assert set(web.STATUS_CODES) == set(DownloadError.__subclasses__())


def test_a_missing_project_name_is_explained() -> None:
    answer = client.get("/api/scan")
    assert answer.status_code == 400
    assert "owner/name" in answer.json()["errors"][0]


def test_health_names_the_version(monkeypatch: pytest.MonkeyPatch) -> None:
    assert client.get("/health").json() == {"status": "ok", "version": "local"}
    monkeypatch.setenv("CONTAINER_APP_REVISION", "workflow-fixer--c4d83ba0-12-1")
    assert client.get("/health").json()["version"] == "workflow-fixer--c4d83ba0-12-1"


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("/", "text/html"),
        ("/static/style.css", "text/css"),
        ("/static/script.js", "javascript"),
        ("/static/icon.svg", "image/svg+xml"),
        ("/health", "application/json"),
        ("/api/scan", "application/json"),
        ("/missing", "application/json"),
    ],
)
def test_every_answer_has_the_safety_headers(path: str, kind: str) -> None:
    answer = client.get(path)

    assert kind in answer.headers["content-type"]
    assert answer.headers["x-content-type-options"] == "nosniff"
    policy = answer.headers["content-security-policy"]
    assert policy.startswith("default-src 'none'; script-src 'self'; style-src 'self'")
    assert "unsafe" not in policy
    assert "http" not in policy


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/static/../app.py"])
def test_nothing_else_is_served(path: str) -> None:
    assert client.get(path).status_code == 404


def test_the_page_needs_no_inline_code_and_no_other_server() -> None:
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"<style|\sstyle=|\son\w+=|<script>|//", page)


def test_the_script_never_creates_html_from_text() -> None:
    # The browser check proves it for one workflow. This keeps it true when the script changes.
    script = (STATIC / "script.js").read_text(encoding="utf-8")
    assert "textContent" in script
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in script


# Limits


def _scan(project: str, forwarded_for: str | None = None) -> httpx2.Response:
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for else {}
    return client.get("/api/scan", params={"project": project}, headers=headers)


def test_the_eleventh_scan_in_a_minute_is_refused_politely(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    for number in range(10):
        assert _scan(f"some/project{number}").status_code == 200
        clock.now += 1

    refused = _scan("some/project10")

    assert refused.status_code == 429
    assert refused.headers["retry-after"] == "50"
    assert refused.json() == {
        "format_version": 1,
        "workflows": [],
        "errors": ["You can check 10 projects per minute. Try again in 50 seconds."],
    }
    assert _scan("some/project0").status_code == 429, "also when the answer is remembered"
    clock.now += 50
    assert _scan("some/project10").status_code == 200


def test_a_typing_mistake_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    assert {_scan("no-project").status_code for _ in range(20)} == {400}
    assert _scan("some/project").status_code == 200


def test_behind_the_proxy_a_made_up_address_does_not_help(monkeypatch: pytest.MonkeyPatch) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    monkeypatch.setenv(web.BEHIND_PROXY, "1")
    # The proxy adds the real address at the end.
    answers = [_scan("a/b", f"198.51.100.{n}, 203.0.113.7").status_code for n in range(11)]
    assert answers == [200] * 10 + [429]
    assert _scan("a/b", "203.0.113.8").status_code == 200, "somebody else"


def test_without_a_proxy_the_header_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    answers = [_scan("a/b", f"203.0.113.{n}").status_code for n in range(11)]
    assert answers == [200] * 10 + [429]


def test_a_remembered_answer_says_how_old_it_is(
    monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    first = _scan("some/project")
    _download_gives(monkeypatch, {"other.yml": "on: push"})
    clock.now += 125

    second = _scan("https://github.com/Some/Project")

    assert second.content == first.content
    assert (first.headers["age"], second.headers["age"]) == ("0", "125")
    assert first.headers["cache-control"] == "no-store"


def test_the_website_answers_while_scans_are_stuck(monkeypatch: pytest.MonkeyPatch) -> None:
    release = threading.Event()

    def stuck(project: str) -> dict[str, str]:
        release.wait(10)
        return {"a.yml": "on: push"}

    monkeypatch.setattr(web, "download_workflows", stuck)

    async def visit() -> tuple[int, int, list[int]]:
        transport = httpx2.ASGITransport(app=web.app)
        async with httpx2.AsyncClient(transport=transport, base_url="http://test") as visitor:
            waiting = [
                asyncio.create_task(visitor.get("/api/scan", params={"project": f"a/{number}"}))
                for number in range(MAX_AT_ONCE)
            ]
            try:
                while len(web.scans._running) < MAX_AT_ONCE:
                    await asyncio.sleep(0.001)
                async with asyncio.timeout(3):
                    health = await visitor.get("/health")
                    busy = await visitor.get("/api/scan", params={"project": "one/more"})
            finally:
                release.set()
            return (
                health.status_code,
                busy.status_code,
                [answer.status_code for answer in await asyncio.gather(*waiting)],
            )

    assert asyncio.run(visit()) == (200, 503, [200] * MAX_AT_ONCE)


def test_only_one_scan_at_a_time_uses_the_processor(monkeypatch: pytest.MonkeyPatch) -> None:
    _download_gives(monkeypatch, {"a.yml": "on: push"})
    now, most = 0, 0

    def count(files: dict[str, str]) -> tuple[list[object], list[str]]:
        nonlocal now, most
        now += 1
        most = max(most, now)
        time.sleep(0.02)
        now -= 1
        return [], []

    monkeypatch.setattr(web, "scan_files", count)
    with ThreadPoolExecutor(4) as threads:
        list(threads.map(web._scan, ["a/1", "a/2", "a/3", "a/4"]))
    assert most == 1


def test_the_page_explains_a_refusal_and_an_old_answer() -> None:
    script = (STATIC / "script.js").read_text(encoding="utf-8")
    assert "response.status === 429" in script
    assert 'response.headers.get("Age")' in script
