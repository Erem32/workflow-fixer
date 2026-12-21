from pathlib import Path

import pytest

from workflow_fixer.parser import (
    WorkflowParseError,
    find_workflow_files,
    parse_workflow_file,
    parse_workflow_text,
)

BASIC = """
name: CI
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
env:
  PYTHON_VERSION: 3.12
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
      - name: Install
        run: pip install -e .
  deploy:
    needs: test
    if: github.ref == 'refs/heads/main'
    runs-on: [self-hosted, linux]
    permissions: write-all
    steps:
      - run: |
          echo "deploying"
          ./deploy.sh
"""


def test_parses_name_triggers_and_permissions() -> None:
    workflow = parse_workflow_text(BASIC)

    assert workflow.name == "CI"
    assert workflow.trigger_events() == ["push", "pull_request"]
    assert workflow.triggers[0].config == {"branches": ["main"]}
    assert workflow.triggers[1].config == {}  # `pull_request:` with no settings
    assert workflow.permissions == {"contents": "read"}
    assert workflow.env == {"PYTHON_VERSION": "3.12"}  # numbers are kept as text


def test_parses_jobs_and_steps() -> None:
    test_job, deploy_job = parse_workflow_text(BASIC).jobs

    assert test_job.id == "test"
    assert test_job.runs_on == "ubuntu-latest"
    assert test_job.permissions is None
    assert [step.index for step in test_job.steps] == [1, 2]
    assert test_job.steps[0].uses == "actions/checkout@v4"
    assert test_job.steps[0].with_ == {"persist-credentials": "false"}
    assert test_job.steps[1].name == "Install"
    assert test_job.steps[1].run == "pip install -e ."

    assert deploy_job.needs == ("test",)  # a single string becomes a one-item tuple
    assert deploy_job.condition == "github.ref == 'refs/heads/main'"
    assert deploy_job.runs_on == "self-hosted, linux"
    assert deploy_job.permissions == "write-all"
    assert deploy_job.steps[0].label == 'run: echo "deploying"'


@pytest.mark.parametrize(
    ("on_block", "expected"),
    [
        ("on: push", ["push"]),
        ("on: [push, pull_request_target]", ["push", "pull_request_target"]),
        (
            "on:\n  workflow_dispatch:\n  schedule:\n    - cron: '0 0 * * *'",
            ["workflow_dispatch", "schedule"],
        ),
        ('"on": push', ["push"]),  # quoted key, which YAML does not turn into True
    ],
)
def test_accepts_every_trigger_shape(on_block: str, expected: list[str]) -> None:
    text = f"{on_block}\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps: []\n"
    assert parse_workflow_text(text).trigger_events() == expected


def test_env_values_become_the_text_github_passes_on() -> None:
    text = "on: push\nenv: {A: true, B: false, C: , D: 3.12}\njobs: {a: {steps: []}}\n"
    assert parse_workflow_text(text).env == {"A": "true", "B": "false", "C": "", "D": "3.12"}


def test_reusable_workflow_job_has_no_steps() -> None:
    text = "on: push\njobs:\n  call:\n    uses: org/repo/.github/workflows/build.yml@main\n"
    job = parse_workflow_text(text).jobs[0]
    assert job.uses == "org/repo/.github/workflows/build.yml@main"
    assert job.steps == ()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("on: push\njobs: [", "invalid YAML"),
        ("- just\n- a list\n", "mapping at the top level"),
        ("jobs:\n  a:\n    steps: []\n", "missing `on:`"),
        ("on: push\n", "missing `jobs:`"),
        ("on: push\njobs: {}\n", "missing `jobs:`"),
        ("on: push\njobs: [a]\n", "missing `jobs:`"),
        ("on: push\njobs:\n  a: nope\n", "job 'a' must be a mapping"),
        ("on: push\njobs:\n  a:\n    steps: nope\n", "must be a list"),
        ("on: push\njobs:\n  a:\n    steps: [nope]\n", "step 1 of job 'a'"),
    ],
)
def test_rejects_broken_workflows_with_a_clear_message(text: str, message: str) -> None:
    with pytest.raises(WorkflowParseError, match=message):
        parse_workflow_text(text, "broken.yml")


def test_finds_only_workflow_files_in_order(tmp_path: Path) -> None:
    folder = tmp_path / ".github" / "workflows"
    folder.mkdir(parents=True)
    for name in ["release.yaml", "ci.yml", "notes.txt"]:
        (folder / name).write_text("on: push\njobs:\n  a:\n    steps: []\n", encoding="utf-8")

    files = find_workflow_files(tmp_path)

    assert [f.name for f in files] == ["ci.yml", "release.yaml"]
    assert parse_workflow_file(files[0]).path == str(files[0])


def test_a_folder_named_like_a_workflow_is_skipped(tmp_path: Path) -> None:
    (tmp_path / ".github" / "workflows" / "old.yml").mkdir(parents=True)
    assert find_workflow_files(tmp_path) == []


def test_repository_without_workflows_returns_empty_list(tmp_path: Path) -> None:
    assert find_workflow_files(tmp_path) == []


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("env: {DAY: 2026-13-45}", "invalid YAML"),  # looks like a date, but month 13
        ("env: {FLAG: !!bool maybe}", "invalid YAML"),
        ("env: " + "[" * 3000 + "]" * 3000, "invalid YAML"),
        ("env: {BIG: 0x" + "f" * 5000 + "}", "cannot be read"),  # too long to write out
        ("jobs: {a: {needs: 1}}", "`needs` of job 'a' must be a string or a list"),
        ('jobs: {"a\\e[2J": 1}', r"job 'a\\x1b\[2J' must be a mapping"),  # shown, not obeyed
    ],
)
def test_odd_values_are_reported_instead_of_crashing(extra: str, message: str) -> None:
    text = f"on: push\n{extra}\n"
    if "jobs:" not in extra:
        text += "jobs: {a: {steps: []}}\n"
    with pytest.raises(WorkflowParseError, match=message):
        parse_workflow_text(text)


def test_a_file_that_is_not_utf8_is_reported_by_name(tmp_path: Path) -> None:
    file = tmp_path / "old.yml"
    file.write_bytes("name: Zażółć\non: push".encode("cp1250"))

    with pytest.raises(WorkflowParseError, match=r"old\.yml: cannot be read as UTF-8 text"):
        parse_workflow_file(file)


def _yaml_bomb(line: str, levels: int) -> str:
    """Each level refers ten times to the one before, so every level is ten times bigger."""
    lines = ["x0: &a0 {k: 1}"]
    for level in range(1, levels + 1):
        references = ", ".join([f"*a{level - 1}"] * 10)
        lines.append(f"x{level}: &a{level} " + line.replace("REFS", references))
    return "\n".join([*lines, "on: push", "jobs: {a: {steps: []}}", ""])


@pytest.mark.parametrize(
    "text",
    [
        _yaml_bomb("[REFS]", levels=30),
        _yaml_bomb("{<<: [REFS]}", levels=30),  # `<<` copies the keys of other mappings
        "on: push\njobs: {a: {steps: &s [{run: x, with: *s}]}}\n",  # contains itself
    ],
    ids=["lists", "merge keys", "endless"],
)
def test_a_file_that_unfolds_without_end_is_refused(text: str) -> None:
    with pytest.raises(WorkflowParseError, match="longer than 1,000,000 characters"):
        parse_workflow_text(text)


def test_normal_references_still_work() -> None:
    workflow = parse_workflow_text("""
on: push
jobs:
  a: &job
    runs-on: ubuntu-latest
    steps: &steps
      - run: pytest
  b:
    <<: *job
    needs: a
  c:
    steps: *steps
""")

    assert [job.steps for job in workflow.jobs] == [workflow.jobs[0].steps] * 3
    assert workflow.jobs[1].runs_on == "ubuntu-latest"
