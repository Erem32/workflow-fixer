"""Turns workflow YAML into the shared models. It does nothing else: no security checks here.

GitHub workflow YAML is flexible: the same setting can be written in several
shapes. This module accepts all of those shapes and hands the rest of the
project one consistent shape, so no rule ever has to care how a value was written.
"""

from pathlib import Path
from typing import Any

import yaml

from workflow_fixer.models import Job, Permissions, Step, Trigger, Workflow

WORKFLOWS_DIR = Path(".github") / "workflows"
# In characters, after unfolding. Far more than a real workflow needs.
MAX_UNFOLDED_SIZE = 1_000_000


class WorkflowParseError(ValueError):
    """The file is not a workflow we can read. The message says why."""


def find_workflow_files(repo_root: Path) -> list[Path]:
    """Return the workflow files of a repository, sorted so output is stable."""
    folder = repo_root / WORKFLOWS_DIR
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.suffix in {".yml", ".yaml"} and p.is_file())


def parse_workflow_file(path: Path) -> Workflow:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise WorkflowParseError(f"{path}: cannot be read as UTF-8 text ({error})") from None
    return parse_workflow_text(text, str(path))


def parse_workflow_text(text: str, path: str = "<memory>") -> Workflow:
    try:
        # compose reads the structure without unfolding it, so a dangerous file is still small here.
        if _unfolded_size(yaml.compose(text, Loader=yaml.SafeLoader), {}) > MAX_UNFOLDED_SIZE:
            raise ValueError(f"unfolded, it is longer than {MAX_UNFOLDED_SIZE:,} characters")
        data = yaml.safe_load(text)
    except Exception as error:
        # Not only YAMLError: for a date such as 2026-13-45 or very deep nesting, PyYAML lets
        # other errors through. Whatever it is, one bad file must not stop the whole scan.
        raise WorkflowParseError(f"{path}: invalid YAML ({error})") from None

    try:
        return _parse_workflow(data, path)
    except WorkflowParseError:
        raise
    except ValueError as error:
        # Python refuses to write out a number of thousands of digits, such as a long 0xfff...
        raise WorkflowParseError(f"{path}: a value cannot be read ({error})") from None


def _parse_workflow(data: Any, path: str) -> Workflow:
    if not isinstance(data, dict):
        raise WorkflowParseError(f"{path}: a workflow must be a mapping at the top level")

    # YAML 1.1 (which PyYAML follows) reads the bare word `on` as the boolean True,
    # so `on: push` arrives as {True: "push"}. GitHub means the key "on".
    if True in data and "on" not in data:
        data["on"] = data.pop(True)

    if "on" not in data:
        raise WorkflowParseError(f"{path}: missing `on:` (what starts the workflow)")
    jobs = data.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        raise WorkflowParseError(f"{path}: missing `jobs:` or it is empty")

    return Workflow(
        path=path,
        name=_optional_str(data.get("name")),
        triggers=_parse_triggers(data["on"], path),
        permissions=_parse_permissions(data.get("permissions")),
        env=_str_mapping(data.get("env")),
        jobs=tuple(_parse_job(str(job_id), body, path) for job_id, body in jobs.items()),
    )


def _unfolded_size(node: yaml.Node | None, sizes: dict[int, int]) -> int:
    """How many characters `node` holds once every reference is replaced by what it points at.

    YAML can name a part (`&a`) and use it again (`*a`). When references contain references,
    a few lines can stand for billions of characters. `sizes` remembers each part's size, so
    every part is measured once, however often it is used.
    """
    if node is None:  # an empty file
        return 0
    if id(node) not in sizes:
        # Until it is measured, a part counts as too big: if we meet it again before then, it
        # contains itself and would never end.
        sizes[id(node)] = MAX_UNFOLDED_SIZE + 1
        if isinstance(node, yaml.MappingNode):
            children = [part for pair in node.value for part in pair]
        elif isinstance(node, yaml.SequenceNode):
            children = node.value
        else:
            children = []
        own = 1 if children else 1 + len(node.value)
        sizes[id(node)] = own + sum(_unfolded_size(child, sizes) for child in children)
    return sizes[id(node)]


def _parse_triggers(raw: Any, path: str) -> tuple[Trigger, ...]:
    # Three accepted shapes:
    #   on: push                      -> a single event name
    #   on: [push, pull_request]      -> a list of event names
    #   on: {push: {branches: [main]}} -> a mapping of event name to its settings
    if isinstance(raw, str):
        return (Trigger(event=raw),)
    if isinstance(raw, list):
        return tuple(Trigger(event=str(event)) for event in raw)
    if isinstance(raw, dict):
        return tuple(
            Trigger(event=str(event), config=dict(config) if isinstance(config, dict) else {})
            for event, config in raw.items()
        )
    raise WorkflowParseError(f"{path}: `on:` must be a string, a list or a mapping")


def _parse_permissions(raw: Any) -> Permissions:
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return {str(scope): str(level) for scope, level in raw.items()}
    return str(raw)


def _parse_job(job_id: str, body: Any, path: str) -> Job:
    if not isinstance(body, dict):
        raise WorkflowParseError(f"{path}: job {job_id!r} must be a mapping")

    raw_steps = body.get("steps") or []
    if not isinstance(raw_steps, list):
        raise WorkflowParseError(f"{path}: `steps` of job {job_id!r} must be a list")

    needs = body.get("needs") or []
    if isinstance(needs, str):
        needs = [needs]
    if not isinstance(needs, list):
        raise WorkflowParseError(f"{path}: `needs` of job {job_id!r} must be a string or a list")

    return Job(
        id=job_id,
        name=_optional_str(body.get("name")),
        runs_on=_format_runs_on(body.get("runs-on")),
        permissions=_parse_permissions(body.get("permissions")),
        needs=tuple(str(n) for n in needs),
        condition=_optional_str(body.get("if")),
        env=_str_mapping(body.get("env")),
        steps=tuple(
            _parse_step(index, raw, job_id, path) for index, raw in enumerate(raw_steps, start=1)
        ),
        uses=_optional_str(body.get("uses")),
    )


def _parse_step(index: int, raw: Any, job_id: str, path: str) -> Step:
    if not isinstance(raw, dict):
        raise WorkflowParseError(f"{path}: step {index} of job {job_id!r} must be a mapping")
    return Step(
        index=index,
        name=_optional_str(raw.get("name")),
        uses=_optional_str(raw.get("uses")),
        run=_optional_str(raw.get("run")),
        with_=_str_mapping(raw.get("with")),
        env=_str_mapping(raw.get("env")),
    )


def _format_runs_on(raw: Any) -> str | None:
    # `runs-on` can be a label, a list of labels, or a mapping such as {group: ..., labels: ...}.
    if raw is None:
        return None
    if isinstance(raw, list):
        return ", ".join(str(label) for label in raw)
    if isinstance(raw, dict):
        return ", ".join(f"{key}={value}" for key, value in raw.items())
    return str(raw)


def _str_mapping(raw: Any) -> dict[str, str]:
    # Values like `python-version: 3.12` arrive as numbers. Keep everything as text,
    # because that is what GitHub passes on to the step.
    if not isinstance(raw, dict):
        return {}
    return {str(key): _to_text(value) for key, value in raw.items()}


def _to_text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"  # match how GitHub writes booleans
    return "" if value is None else str(value)


def _optional_str(raw: Any) -> str | None:
    return None if raw is None else str(raw)
