"""Builds nothing: it only reads the files that say how the image is made."""

import re
import runpy
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")
TOOL = runpy.run_path(str(ROOT / "tools" / "lock_requirements.py"))


def _plain(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _entries(file: str) -> list[str]:
    lines = (ROOT / file).read_text(encoding="utf-8").splitlines()
    return [line for line in lines if not line.startswith("#")]


def test_every_dependency_is_in_the_image_at_one_exact_version() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    locked = set()
    for line in _entries("requirements.txt"):
        one_version = r"==[\w.]+| @ https://github\.com/[\w./-]+/archive/[0-9a-f]{40}\.tar\.gz"
        match = re.fullmatch(rf"([\w.-]+)(?:{one_version}) --hash=sha256:[0-9a-f]{{64}}", line)
        assert match, line
        locked.add(_plain(match[1]))

    needed = {_plain(re.split(r"[<>=~! \[]", entry)[0]) for entry in project["dependencies"]}
    assert needed
    assert needed <= locked, "run tools/lock_requirements.py"


def test_the_image_gets_the_same_commit_of_the_scheduler_as_pyproject_names() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    [scheduler] = [entry for entry in project["dependencies"] if "git+" in entry]
    archive = TOOL["without_git"](scheduler)
    assert archive != scheduler
    assert [line for line in _entries("requirements.txt") if line.startswith(archive + " --hash")]


def test_a_branch_or_another_place_is_not_one_exact_version() -> None:
    commit = "a" * 40
    for address in (
        "https://github.com/o/r@main",
        "https://github.com/o/r",
        f"https://example.com/o/r@{commit}",
    ):
        with pytest.raises(SystemExit):
            TOOL["without_git"](f"name @ git+{address}")


def test_the_scheduler_is_built_with_one_exact_tool() -> None:
    [tool] = _entries("requirements-build.txt")
    assert re.fullmatch(r"setuptools==[\w.]+ --hash=sha256:[0-9a-f]{64}", tool)
    installs = re.findall(r"^RUN pip install(.*?[^\\])$", DOCKERFILE, re.MULTILINE | re.DOTALL)
    assert len(installs) == 2
    assert all("--require-hashes" in install for install in installs)
    assert "--no-build-isolation" in installs[1]


def test_the_base_image_is_exactly_one() -> None:
    bases = re.findall(r"^FROM (\S+)", DOCKERFILE, re.MULTILINE)
    assert len(bases) == 2
    assert len(set(bases)) == 1
    assert re.search(r"@sha256:[0-9a-f]{64}$", bases[0])


def test_the_website_does_not_run_as_the_admin_user() -> None:
    assert re.findall(r"^USER (\S+)", DOCKERFILE, re.MULTILINE) == ["10001:10001"]


def test_only_named_files_get_into_the_image() -> None:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    rules = [line for line in lines if line and not line.startswith("#")]
    assert rules == [
        "*",
        "!requirements.txt",
        "!requirements-build.txt",
        "!src/workflow_fixer",
        "**/__pycache__",
    ]
