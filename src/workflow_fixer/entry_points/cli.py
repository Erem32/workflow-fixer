"""The `wg` command. It only wires modules together: find files, parse, scan, print.

Usage:
    wg scan <repository folder or workflow file> [--format text|json]
    wg fix <workflow file> [--write]
"""

import argparse
import difflib
import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

from workflow_fixer.github_files import DownloadError
from workflow_fixer.models import Finding, Workflow
from workflow_fixer.parser import WorkflowParseError, find_workflow_files, parse_workflow_file
from workflow_fixer.pipeline import scan
from workflow_fixer.repair import RepairRefused, pin_actions
from workflow_fixer.report import describe_findings, describe_workflow, json_report, visible

# The usual meaning for scanners, so CI systems can act on the result:
# any code other than 0 fails a GitHub Actions step.
EXIT_CLEAN = 0
EXIT_FINDINGS = 1
EXIT_ERROR = 2


def main(argv: list[str] | None = None) -> int:
    _never_crash_on_characters()
    parser = argparse.ArgumentParser(prog="wg", description="Analyse GitHub Actions workflows.")
    commands = parser.add_subparsers(dest="command", required=True)
    scan = commands.add_parser("scan", help="check the workflows of a repository or file")
    scan.add_argument("target", type=Path, help="repository folder or a single workflow file")
    scan.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="text for people (default), or JSON for other programs",
    )
    fix = commands.add_parser("fix", help="pin the actions in a workflow file to exact commits")
    fix.add_argument("file", type=Path, help="a single workflow file")
    fix.add_argument(
        "--write",
        action="store_true",
        help="change the file instead of only showing the difference",
    )
    args = parser.parse_args(argv)

    if args.command == "scan":
        return _scan(args.target, as_json=args.format == "json")
    if args.command == "fix":
        return _fix(args.file, write=args.write)
    return EXIT_ERROR  # argparse already rejects unknown commands, this is a safety net


def _never_crash_on_characters() -> None:
    """Print `?` for a character the output cannot store, such as an emoji in an old Windows
    character set. Without this, `wg scan . > report.txt` would stop with an error."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")


def _print_error(message: str) -> None:
    # The message can quote a line of a broken workflow, so it is cleaned like the report.
    for line in f"error: {message}".split("\n"):
        print(visible(line), file=sys.stderr)


def _scan(target: Path, as_json: bool) -> int:
    if target.is_file():
        files = [target]
    elif target.is_dir():
        files = find_workflow_files(target)
    else:
        message = f"{target} does not exist"
        _print_error(message)
        if as_json:
            print(json_report([], [message]))
        return EXIT_ERROR

    if not files:
        # Nothing to check means nothing dangerous to report.
        print(f"No workflow files found in {target / '.github' / 'workflows'}", file=sys.stderr)
        if as_json:
            print(json_report([], []))
        return EXIT_CLEAN

    results: list[tuple[Workflow, list[Finding]]] = []
    errors: list[str] = []
    for path in files:
        try:
            workflow = parse_workflow_file(path)
        except WorkflowParseError as error:
            _print_error(str(error))
            errors.append(str(error))  # keep going so one broken file does not hide the others
            continue
        findings = scan(workflow)  # the pipeline runs every rule
        if not as_json:  # text is printed file by file, JSON only makes sense as one whole
            if results:
                print()  # a blank line between workflows, never before the first one
            print(describe_workflow(workflow))
            print(describe_findings(findings))
        results.append((workflow, findings))

    if as_json:
        print(json_report(results, errors))

    # An error wins: the scan was incomplete, so "clean" or "findings" would be misleading.
    if errors:
        return EXIT_ERROR
    return EXIT_FINDINGS if any(findings for _, findings in results) else EXIT_CLEAN


def _fix(file: Path, write: bool) -> int:
    """The exit code says what is in the file afterwards: 0 everything is pinned, 1 it isn't."""
    try:
        # Bytes, because reading as text would turn Windows line endings into others.
        before = file.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        _print_error(f"{file}: cannot be read as UTF-8 text ({error})")
        return EXIT_ERROR
    try:
        repair = pin_actions(before, str(file))
    except (WorkflowParseError, DownloadError, RepairRefused) as error:
        _print_error(str(error))
        return EXIT_ERROR

    for problem in repair.problems:
        print(visible(f"not pinned: {problem}"), file=sys.stderr)
    if not repair.pinned:
        if not repair.problems:
            print("Nothing to pin")
        return EXIT_FINDINGS if repair.problems else EXIT_CLEAN

    for line in _difference(before, repair.after, str(file)):
        print(visible(line))
    if not write:
        print("Nothing was changed. --write changes the file.", file=sys.stderr)
        return EXIT_FINDINGS
    try:
        _replace(file, before, repair.after)
    except OSError as error:
        _print_error(f"{file}: cannot be written ({error})")
        return EXIT_ERROR
    print(visible(f"Changed {file}"), file=sys.stderr)
    return EXIT_FINDINGS if repair.problems else EXIT_CLEAN


def _difference(before: str, after: str, name: str) -> list[str]:
    # Only real line breaks count. `splitlines` also splits at characters that look like none.
    old, new = ([line.rstrip("\r") for line in text.split("\n")] for text in (before, after))
    return list(difflib.unified_diff(old, new, name, f"{name} (repaired)", lineterm=""))


def _replace(file: Path, before: str, after: str) -> None:
    """Write a new file next to the old one, then swap them. So there is never half a file."""
    file = file.resolve()  # a link stays a link
    handle, name = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}.")
    new = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(after.encode("utf-8"))
        shutil.copymode(file, new)
        if file.read_bytes() != before.encode("utf-8"):
            raise OSError("somebody changed it in the meantime")
        os.replace(new, file)
    finally:
        new.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
