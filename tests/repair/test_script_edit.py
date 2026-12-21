import pytest

from workflow_fixer.locate import step_places
from workflow_fixer.repair.edit import apply
from workflow_fixer.repair.script_edit import CannotWrite, step_edits

START = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"


def written(steps: str, added: list[tuple[str, str]], script: str) -> str:
    text = START + steps
    run, env = step_places(text, "a", 1)
    return apply(text, step_edits(text, run, env, added, script))[len(START) :]


def test_lines_go_behind_the_last_variable() -> None:
    steps = "      - env:\n          A: 1\n        run: |\n          echo 1\n"
    assert written(steps, [("B", "${{ x }}")], "echo 2\n") == (
        "      - env:\n          A: 1\n          B: ${{ x }}\n        run: |\n          echo 2\n"
    )


def test_env_comes_in_front_of_run_also_behind_the_dash() -> None:
    assert written("      - run: echo 1\n", [("B", "${{ x }}")], "echo 2") == (
        "      - env:\n          B: ${{ x }}\n        run: echo 2\n"
    )


def test_a_value_is_quoted_only_if_needed() -> None:
    result = written("      - run: x\n", [("B", "${{ a }}: b")], "y")
    assert "          B: '${{ a }}: b'\n" in result
    assert "          C: ${{ a || 'b' }}\n" in written(
        "      - run: x\n", [("C", "${{ a || 'b' }}")], "y"
    )


def test_the_ending_of_a_block_is_kept() -> None:
    strip = written("      - run: |-\n          echo 1\n", [("B", "${{ x }}")], "echo 2\n\n")
    assert strip.endswith("        run: |-\n          echo 2\n")
    lines = written("      - run: |\n          a\n\n          b\n", [("B", "${{ x }}")], "a\n\n  b")
    assert lines.endswith("        run: |\n          a\n\n            b\n")


def test_windows_line_endings_are_used_for_new_lines() -> None:
    text = (START + "      - env:\n          A: 1\n        run: |\n          echo 1\n").replace(
        "\n", "\r\n"
    )
    run, env = step_places(text, "a", 1)
    after = apply(text, step_edits(text, run, env, [("B", "${{ x }}")], "echo 2\na\n"))
    assert "\n" not in after.replace("\r\n", "")


@pytest.mark.parametrize(
    ("steps", "value", "script"),
    [
        ("      - run: x\n", "${{ a }}\nb", "y"),  # a value over two lines
        ("      - run: x\n", "${{ a }}", "y\nz"),  # one line can't become two
        ("      - run: x\n", "${{ a }}", "y: z"),  # this would need quotes
        ("      - run: |\n          x\n", "${{ a }}", "y\r\nz"),
    ],
)
def test_what_cannot_be_written_is_refused(steps: str, value: str, script: str) -> None:
    with pytest.raises(CannotWrite):
        written(steps, [("B", value)], script)
