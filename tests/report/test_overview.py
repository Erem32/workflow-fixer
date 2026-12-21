from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.report import describe_workflow


def test_text_from_a_workflow_cannot_fake_a_line() -> None:
    workflow = parse_workflow_text(r"""
name: "CI\e[2J"
on: "push\n  Findings: none"
permissions: "read-all\n  Findings: none"
jobs:
  "a\n  Findings: none":
    runs-on: "x\n  Findings: none"
    steps:
      - name: "Build\n  Findings: none"
""")

    lines = describe_workflow(workflow).splitlines()

    assert len(lines) == 5  # title, triggers, permissions, one job, one step
    assert lines[0] == "<memory>  (CI?[2J)"
    assert not any(line.startswith("  Findings") for line in lines)


def test_normal_text_is_printed_unchanged() -> None:
    workflow = parse_workflow_text("name: Zażółć 🚀\non: push\njobs: {a: {steps: [{run: x}]}}")

    assert describe_workflow(workflow).splitlines()[0] == "<memory>  (Zażółć 🚀)"


def test_the_whole_layout() -> None:
    workflow = parse_workflow_text(f"""
on: [push, pull_request]
jobs:
  test:
    steps:
      - name: {"a" * 70}
      - name: {"b" * 71}
  release:
    runs-on: {{group: big, labels: linux}}
    needs: [test, lint]
    permissions: {{contents: write, packages: read}}
    steps: []
  call:
    permissions: {{}}
    uses: ./.github/workflows/x.yml
""")

    assert describe_workflow(workflow).splitlines() == [
        "<memory>",
        "  Triggers: push, pull_request",
        "  Permissions: not set (repository default applies)",
        "  Job test",
        f"    1. {'a' * 70}",
        f"    2. {'b' * 67}...",
        "  Job release  [runs-on: group=big, labels=linux; needs: test, lint; "
        "permissions: contents: write, packages: read]",
        "  Job call  [permissions: none]",
        "    calls reusable workflow ./.github/workflows/x.yml",
    ]
