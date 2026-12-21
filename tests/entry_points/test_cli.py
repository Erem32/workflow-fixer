import io
import json
import sys
from pathlib import Path

import pytest

from workflow_fixer.entry_points.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS, main

SHA = "3d3c42e5aac5ba805825da76410c181273ba90b1"

PINNED = f"""
name: Build
on: [push]
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@{SHA}
"""

UNPINNED = """
on: push
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
"""


def _repo_with(tmp_path: Path, files: dict[str, str]) -> Path:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_the_exit_codes_are_the_documented_numbers() -> None:
    # Other programs, such as GitHub Actions, only see the number.
    assert (EXIT_CLEAN, EXIT_FINDINGS, EXIT_ERROR) == (0, 1, 2)


def test_clean_scan_prints_overview_and_no_findings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with(tmp_path, {"build.yml": PINNED})

    assert main(["scan", str(repo)]) == EXIT_CLEAN

    output = capsys.readouterr().out
    assert "(Build)" in output
    assert "Triggers: push" in output
    assert "Permissions: contents: read" in output
    assert "Job build  [runs-on: ubuntu-latest]" in output
    assert f"1. actions/checkout@{SHA}" in output
    assert "Findings: none" in output


def test_findings_are_printed_and_exit_code_is_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with(tmp_path, {"build.yml": UNPINNED})

    assert main(["scan", str(repo)]) == EXIT_FINDINGS

    output = capsys.readouterr().out
    assert "Findings: 1" in output
    assert "MEDIUM  unpinned-action  job build, step 1: actions/checkout@v4" in output


def test_missing_permissions_are_a_finding(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    no_permissions = PINNED.replace("permissions:\n  contents: read\n", "")
    repo = _repo_with(tmp_path, {"build.yml": no_permissions})

    assert main(["scan", str(repo)]) == EXIT_FINDINGS
    assert "LOW     excessive-permissions  workflow: no permissions set for job build" in (
        capsys.readouterr().out
    )


def test_scan_accepts_a_single_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "one.yml"
    file.write_text(PINNED, encoding="utf-8")

    assert main(["scan", str(file)]) == EXIT_CLEAN
    assert "Job build" in capsys.readouterr().out


def test_broken_file_wins_over_findings_but_others_still_print(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with(tmp_path, {"a_broken.yml": "on: push\n", "b_unpinned.yml": UNPINNED})

    assert main(["scan", str(repo)]) == EXIT_ERROR

    captured = capsys.readouterr()
    assert "missing `jobs:`" in captured.err
    assert "Findings: 1" in captured.out
    assert not captured.out.startswith("\n")  # no stray blank line for the broken file


def test_a_clean_file_does_not_hide_the_findings_of_the_one_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with(tmp_path, {"a_unpinned.yml": UNPINNED, "b_pinned.yml": PINNED})

    assert main(["scan", str(repo)]) == EXIT_FINDINGS

    first, second = capsys.readouterr().out.split("\n\n")  # one blank line between the two
    assert "Findings: 1" in first
    assert "Findings: none" in second


def test_repository_without_workflows_is_clean(tmp_path: Path) -> None:
    assert main(["scan", str(tmp_path)]) == EXIT_CLEAN


def test_missing_path(tmp_path: Path) -> None:
    assert main(["scan", str(tmp_path / "nope")]) == EXIT_ERROR


def test_an_emoji_does_not_crash_output_that_cannot_store_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo_with(tmp_path, {"build.yml": PINNED.replace("name: Build", 'name: "🚀 Build"')})
    old_windows_file = io.TextIOWrapper(io.BytesIO(), encoding="cp1250")
    monkeypatch.setattr(sys, "stdout", old_windows_file)

    assert main(["scan", str(repo)]) == EXIT_CLEAN

    old_windows_file.seek(0)
    assert "(? Build)" in old_windows_file.read()


def test_an_unreadable_file_does_not_hide_the_others(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with(tmp_path, {"a.yml": "", "b.yml": UNPINNED})
    (repo / ".github" / "workflows" / "a.yml").write_bytes("name: Zażółć".encode("cp1250"))

    assert main(["scan", str(repo)]) == EXIT_ERROR

    captured = capsys.readouterr()
    assert "a.yml: cannot be read as UTF-8 text" in captured.err
    assert "MEDIUM  unpinned-action  job build, step 1" in captured.out


def test_an_error_message_cannot_print_invisible_characters(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # The message quotes the broken line. U+202E makes a terminal show text backwards.
    repo = _repo_with(tmp_path, {"build.yml": "on: push\nx: 'a \u202e b\n"})

    assert main(["scan", str(repo)]) == EXIT_ERROR
    error = capsys.readouterr().err
    assert "x: 'a ? b" in error
    assert "\u202e" not in error


# --- wg scan --format json ---


def test_json_holds_the_findings_and_errors_and_nothing_else_is_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {"a_broken.yml": "on: push\n", "b_unpinned.yml": UNPINNED, "c_pinned.yml": PINNED}
    repo = _repo_with(tmp_path, files)

    assert main(["scan", str(repo), "--format", "json"]) == EXIT_ERROR

    captured = capsys.readouterr()
    report = json.loads(captured.out)  # fails if anything but the JSON was printed
    unpinned, pinned = report["workflows"]
    assert unpinned["path"].endswith(".github/workflows/b_unpinned.yml")
    assert [(f["rule_id"], f["job_id"], f["step_index"]) for f in unpinned["findings"]] == [
        ("unpinned-action", "build", 1)
    ]
    assert (pinned["name"], pinned["findings"]) == ("Build", [])
    assert len(report["errors"]) == 1
    assert "missing `jobs:`" in report["errors"][0]
    assert "missing `jobs:`" in captured.err  # a person still sees the problem


def test_json_and_text_give_the_same_exit_code(tmp_path: Path) -> None:
    clean = _repo_with(tmp_path / "clean", {"build.yml": PINNED})
    bad = _repo_with(tmp_path / "bad", {"build.yml": UNPINNED})

    assert main(["scan", str(clean), "--format", "json"]) == EXIT_CLEAN
    assert main(["scan", str(bad), "--format", "json"]) == EXIT_FINDINGS
    assert main(["scan", str(bad), "--format", "text"]) == EXIT_FINDINGS


def test_json_when_there_is_nothing_to_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["scan", str(tmp_path), "--format", "json"]) == EXIT_CLEAN
    assert json.loads(capsys.readouterr().out)["workflows"] == []

    missing = tmp_path / "nope"
    assert main(["scan", str(missing), "--format", "json"]) == EXIT_ERROR
    assert json.loads(capsys.readouterr().out)["errors"] == [f"{missing} does not exist"]
