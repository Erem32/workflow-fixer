import json
from dataclasses import replace

import pytest
from distributed_cloud_scheduler.jobs import MAX_PAYLOAD_BYTES, validate_json_object

from workflow_fixer.models import Finding, Severity
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.report import fit_report, json_report
from workflow_fixer.report.fit import size

WORKFLOW = parse_workflow_text("on: push\njobs: {a: {runs-on: x, steps: [{run: ls}]}}", "x.yml")


def _report(findings: dict[str, list[Finding]], errors: list[str] | None = None) -> str:
    return json_report(
        [(replace(WORKFLOW, path=path), found) for path, found in findings.items()], errors or []
    )


def _finding(severity: Severity = Severity.HIGH, message: str = "m", **more: object) -> Finding:
    return replace(Finding("rule", severity, message), **more)  # type: ignore[arg-type]


def test_a_small_report_stays_exactly_the_same() -> None:
    report = _report({"ci.yml": [_finding(message="Zażółć 🙂", notes=("n",))]}, ["broken"])
    assert fit_report(report, MAX_PAYLOAD_BYTES) == json.loads(report)


@pytest.mark.parametrize("letter", ["a", "ż", "🙂", '"', "\n"])
def test_the_limit_is_counted_as_the_scheduler_does_it(letter: str) -> None:
    one = size(json.loads(_report({"ci.yml": [_finding(message=letter)]})))
    empty = size(json.loads(_report({"ci.yml": [_finding(message="")]})))
    room = MAX_PAYLOAD_BYTES - empty
    fitting = letter * (room // (one - empty)) + "a" * (room % (one - empty))

    exact = fit_report(_report({"ci.yml": [_finding(message=fitting)]}), MAX_PAYLOAD_BYTES)
    assert size(exact) == MAX_PAYLOAD_BYTES
    assert "shortened" not in exact
    validate_json_object(exact)  # the scheduler accepts it

    bigger = fit_report(_report({"ci.yml": [_finding(message=fitting + "a")]}), MAX_PAYLOAD_BYTES)
    assert "shortened" in bigger
    validate_json_object(bigger)


def test_the_most_serious_problems_are_kept_and_the_rest_is_counted() -> None:
    text = "ż" * 400
    files = {
        "a.yml": [_finding(Severity.LOW, f"low {n} {text}") for n in range(60)],
        "b.yml": [_finding(Severity.MEDIUM, f"medium {n} {text}") for n in range(60)],
        "c.yml": [_finding(Severity.HIGH, f"high {n} {text}") for n in range(30)],
        "clean.yml": [],
    }
    short = fit_report(_report(files, ["one broken file"]), MAX_PAYLOAD_BYTES)
    validate_json_object(short)

    kept = [finding for workflow in short["workflows"] for finding in workflow["findings"]]
    severities = [finding["severity"] for finding in kept]
    assert severities.count("high") == 30
    assert 0 < severities.count("medium") < 60
    assert severities.count("low") == 0
    assert short["shortened"] == {
        "findings_left_out": 150 - len(kept),
        "workflows_left_out": 4 - len(short["workflows"]),
        "errors_left_out": 1 - len(short["errors"]),
    }
    # Nearly full: the next problem wouldn't have fitted.
    assert size(short) > MAX_PAYLOAD_BYTES - size(kept[-1]) - 100
    assert [workflow["path"] for workflow in short["workflows"]][:2] == ["b.yml", "c.yml"]


def test_one_huge_text_does_not_push_out_the_others() -> None:
    findings = [_finding(message="x" * 200_000), _finding(message="short", notes=("y" * 9_000,))]
    short = fit_report(_report({"ci.yml": findings}, ["z" * 90_000]), MAX_PAYLOAD_BYTES)
    [workflow] = short["workflows"]
    assert workflow["findings"][0]["message"] == "x" * 497 + "..."
    assert workflow["findings"][1]["message"] == "short"
    assert len(workflow["findings"][1]["notes"][0]) == 500
    assert short["errors"] == ["z" * 497 + "..."]
    assert set(short["shortened"].values()) == {0}


@pytest.mark.parametrize("letter", ["x", "🙂", "\x01"])
def test_many_files_and_many_errors_fit_too(letter: str) -> None:
    files = {f"{n}{letter * 400}.yml": [] if n % 2 else [_finding()] for n in range(100)}
    report = _report(files, [f"{n}{letter * 400}" for n in range(100)])
    short = fit_report(report, 20_000)
    assert size(short) <= 20_000
    left_out = short["shortened"]
    assert left_out["workflows_left_out"] == 100 - len(short["workflows"])
    assert left_out["errors_left_out"] == 100 - len(short["errors"])
    assert left_out["workflows_left_out"] > 0


def test_characters_postgresql_cannot_store_are_replaced() -> None:
    report = fit_report(_report({"a.yml": [_finding(message="a\x00b")]}, ["c\udcffd"]), 10_000)
    assert report["workflows"][0]["findings"][0]["message"] == "a\ufffdb"
    assert report["errors"] == ["c\ufffdd"]
    validate_json_object(report)
