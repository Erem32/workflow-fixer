import pytest
import yaml

from workflow_fixer.repair.bash import (
    Quotes,
    heredoc_before,
    name_problem,
    quotes_at,
    shell_problem,
)
from workflow_fixer.untrusted_input import expression_spans

T = "${{ github.event.issue.title }}"


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        (f"echo {T}", Quotes.NONE),
        (f'echo "{T}"', Quotes.DOUBLE),
        (f"echo '{T}'", Quotes.SINGLE),
        (f"echo $'a {T}'", Quotes.SINGLE),
        (f"""echo "it's" {T}""", Quotes.NONE),  # the ' is inside double quotes
        (f"""echo 'say "hi"' "{T}\"""", Quotes.DOUBLE),
        (f'echo "a \\" {T}"', Quotes.DOUBLE),  # an escaped quote doesn't end them
        (f"echo \\' {T}", Quotes.NONE),
        (f'# it\'s a comment\necho "{T}"', Quotes.DOUBLE),  # quotes in comments don't count
        (f"echo a#b '{T}'", Quotes.SINGLE),  # a # inside a word starts no comment
        (f"echo \"${{{{ format('{{0}}', 'x') }}}}\" '{T}'", Quotes.SINGLE),
    ],
)
def test_the_quotes_a_value_stands_in(script: str, expected: Quotes) -> None:
    spans = expression_spans(script)
    assert quotes_at(script, spans)[-1] is expected


def test_two_values_get_their_own_quotes() -> None:
    script = f"echo \"{T}\" '{T}' {T}"
    assert quotes_at(script, expression_spans(script)) == [
        Quotes.DOUBLE,
        Quotes.SINGLE,
        Quotes.NONE,
    ]


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        (f"cat <<EOF\n{T}\nEOF", True),
        (f"cat <<-'END'\n{T}\nEND", True),
        (f'cat <<< "{T}"', False),  # a here-string reads like double quotes
        (f'echo "{T}"\ncat <<EOF\nx\nEOF', False),  # the heredoc comes after the value
    ],
)
def test_a_heredoc_before_a_value(script: str, expected: bool) -> None:
    assert heredoc_before(script, script.index("${{")) is expected


@pytest.mark.parametrize(
    ("name", "allowed"),
    [
        ("TITLE", True),
        ("PR_TITLE_2", True),
        ("A", False),
        ("title", False),
        ("2TITLE", False),
        ("TITLE-X", False),
        ("PATH", False),
        ("IFS", False),
        ("GITHUB_TOKEN", False),
        ("RUNNER_TEMP", False),
        ("BASH_ENV", False),
        ("LD_PRELOAD", False),
        ("NODE_OPTIONS", False),
        ("X" * 41, False),
    ],
)
def test_names_for_new_variables(name: str, allowed: bool) -> None:
    assert (name_problem(name) is None) is allowed


def workflow(job: str = "", top: str = "", runner: str = "ubuntu-latest", step: str = "") -> object:
    return yaml.safe_load(
        f"on: push\n{top}jobs:\n  a:\n    runs-on: {runner}\n{job}"
        f"    steps:\n      - run: x\n{step}"
    )


@pytest.mark.parametrize(
    ("data", "bash"),
    [
        (workflow(), True),
        (workflow(runner="macos-15"), True),
        (workflow(runner="windows-latest"), False),
        (workflow(runner="[self-hosted, linux]"), False),
        (workflow(step="        shell: bash\n"), True),
        (workflow(step="        shell: pwsh\n"), False),
        (workflow(step="        shell: sh\n"), False),
        (workflow(job="    defaults:\n      run:\n        shell: python\n"), False),
        (workflow(top="defaults:\n  run:\n    shell: bash\n", runner="windows-latest"), True),
        (workflow(top="defaults:\n  run:\n    shell: bash\n", step="        shell: cmd\n"), False),
    ],
)
def test_only_bash_scripts(data: object, bash: bool) -> None:
    assert isinstance(data, dict)
    assert (shell_problem(data, "a", 1) is None) is bash
