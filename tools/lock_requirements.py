"""Writes the exact packages for the Docker image, with their hashes, into two files:

- requirements.txt: what the website needs while it runs.
- requirements-build.txt: what turns the scheduler's source into a package. It isn't in the image.

Run it inside the image's own Python, after changing the dependencies in pyproject.toml or to get
newer versions. docs/setup.md has the command.
"""

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

HEADER = """\
# The exact packages in the Docker image, for Python 3.12 on Linux (x86-64). pyproject.toml says
# what we need, this file says which files we get. Written by tools/lock_requirements.py.
"""
BUILD_HEADER = """\
# Only used while the image is built: it turns the scheduler's source into a package.
# Written by tools/lock_requirements.py.
"""

# The scheduler's own pyproject.toml asks for this.
BUILD_TOOLS = ["setuptools>=75"]

_GIT_ADDRESS = re.compile(
    r"([\w.-]+) @ git\+(https://github\.com/[\w.-]+/[\w.-]+)@([0-9a-f]{40})", re.ASCII
)


def without_git(requirement: str) -> str:
    """The same commit as a file to download: pip can't give a git address a hash."""
    if "git+" not in requirement:
        return requirement
    match = _GIT_ADDRESS.fullmatch(requirement)
    if not match:
        raise SystemExit(f"Not a GitHub project at one full commit: {requirement}")
    return f"{match[1]} @ {match[2]}/archive/{match[3]}.tar.gz"


def line_for(package: dict[str, object]) -> str:
    """One line of requirements.txt, from one entry of pip's report."""
    match package:
        case {
            "metadata": {"name": str(name), "version": str(version)},
            "download_info": {"url": str(url), "archive_info": {"hashes": {"sha256": str(digest)}}},
            "is_direct": bool(is_direct),
        }:
            exact = f" @ {url}" if is_direct else f"=={version}"
            return f"{name.lower()}{exact} --hash=sha256:{digest}\n"
    raise SystemExit("pip's report looks different than expected.")


def lock(requirements: list[str], file: str, header: str) -> None:
    report = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", "--dry-run", "--ignore-installed"]
        + ["--only-binary", ":all:", "--report", "-", *requirements],
        check=True,
        stdout=subprocess.PIPE,
    )
    lines = sorted(line_for(package) for package in json.loads(report.stdout)["install"])
    Path(file).write_text(header + "".join(lines), encoding="utf-8")


def main() -> None:
    project = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    needed = [without_git(requirement) for requirement in project["dependencies"]]
    lock(needed, "requirements.txt", HEADER)
    lock(BUILD_TOOLS, "requirements-build.txt", BUILD_HEADER)


if __name__ == "__main__":
    main()
