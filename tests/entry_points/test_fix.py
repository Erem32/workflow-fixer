import os
from collections.abc import Iterable
from pathlib import Path

import pytest

from workflow_fixer.entry_points.cli import EXIT_CLEAN, EXIT_ERROR, EXIT_FINDINGS, main
from workflow_fixer.github_files import GitHubUnreachable, Lookup, Version
from workflow_fixer.repair import Repair, pin_actions

SHA = "1" * 40
BEFORE = b"on: push\r\npermissions: {}\r\njobs:\r\n  a:\r\n    uses: a/b/c.yml@v1\r\n"
AFTER = BEFORE.replace(b"@v1", f"@{SHA} # v1".encode())
GONE = b"  b:\r\n    uses: a/b/c.yml@gone\r\n"


@pytest.fixture(autouse=True)
def github(monkeypatch: pytest.MonkeyPatch) -> None:
    def find(versions: Iterable[Version], *, access: str | None) -> dict[Version, Lookup]:
        return {v: Lookup(SHA if v.ref == "v1" else None, "unknown") for v in versions}

    monkeypatch.setattr("workflow_fixer.repair.pin.find_commits", find)


@pytest.fixture
def file(tmp_path: Path) -> Path:
    path = tmp_path / "ci.yml"
    path.write_bytes(BEFORE)
    return path


def test_without_write_it_only_shows_the_difference(
    file: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["fix", str(file)]) == EXIT_FINDINGS

    output = capsys.readouterr()
    assert "-    uses: a/b/c.yml@v1\n" in output.out
    assert f"+    uses: a/b/c.yml@{SHA} # v1\n" in output.out
    assert "Nothing was changed" in output.err
    assert file.read_bytes() == BEFORE


def test_write_changes_the_file_and_leaves_nothing_else_behind(file: Path) -> None:
    file.chmod(0o644)
    mode = file.stat().st_mode

    assert main(["fix", str(file), "--write"]) == EXIT_CLEAN

    assert file.read_bytes() == AFTER
    assert file.stat().st_mode == mode
    assert os.listdir(file.parent) == ["ci.yml"]
    assert main(["fix", str(file), "--write"]) == EXIT_CLEAN
    assert file.read_bytes() == AFTER


def test_what_is_left_gives_code_1(file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file.write_bytes(BEFORE + GONE)

    assert main(["fix", str(file), "--write"]) == EXIT_FINDINGS

    assert "not pinned: job b" in capsys.readouterr().err
    assert file.read_bytes() == AFTER + GONE


def test_nothing_to_pin(file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file.write_bytes(AFTER)
    assert main(["fix", str(file)]) == EXIT_CLEAN
    assert capsys.readouterr().out == "Nothing to pin\n"


@pytest.mark.parametrize("content", [b"on: [", b"\xff\xfe", None])
def test_a_file_that_cannot_be_read(
    file: Path, content: bytes | None, capsys: pytest.CaptureFixture[str]
) -> None:
    if content is None:
        file.unlink()
    else:
        file.write_bytes(content)
    assert main(["fix", str(file), "--write"]) == EXIT_ERROR
    assert capsys.readouterr().err.startswith("error: ")


def test_github_is_down(
    file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def down(versions: Iterable[Version], *, access: str | None) -> dict[Version, Lookup]:
        raise GitHubUnreachable("GitHub can't be reached right now.")

    monkeypatch.setattr("workflow_fixer.repair.pin.find_commits", down)

    assert main(["fix", str(file), "--write"]) == EXIT_ERROR
    assert "can't be reached" in capsys.readouterr().err
    assert file.read_bytes() == BEFORE


def test_a_refused_repair_changes_nothing(
    file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("workflow_fixer.repair.pin.check", lambda *_: ["it looks wrong"])

    assert main(["fix", str(file), "--write"]) == EXIT_ERROR
    assert "refused: it looks wrong" in capsys.readouterr().err
    assert file.read_bytes() == BEFORE


def test_a_failed_write_leaves_the_old_file(file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("workflow_fixer.entry_points.cli.os.replace", fail)

    assert main(["fix", str(file), "--write"]) == EXIT_ERROR
    assert file.read_bytes() == BEFORE
    assert os.listdir(file.parent) == ["ci.yml"]


def test_a_file_that_changed_meanwhile_is_not_overwritten(
    file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def slow(text: str, path: str) -> Repair:
        repair = pin_actions(text, path)
        file.write_bytes(BEFORE + b"# new\r\n")
        return repair

    monkeypatch.setattr("workflow_fixer.entry_points.cli.pin_actions", slow)

    assert main(["fix", str(file), "--write"]) == EXIT_ERROR
    assert "in the meantime" in capsys.readouterr().err
    assert file.read_bytes() == BEFORE + b"# new\r\n"


def test_hidden_characters_are_not_printed(file: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file.write_bytes(BEFORE + "# \u202e\u200b hidden\r\n".encode())
    assert main(["fix", str(file)]) == EXIT_FINDINGS
    output = capsys.readouterr().out
    assert "hidden" in output
    assert "\u202e" not in output
    assert "\u200b" not in output
