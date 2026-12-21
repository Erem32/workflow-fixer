import pytest

from workflow_fixer.locate import CannotLocate, Env, Script, step_places

START = "on: push\njobs:\n  a:\n    runs-on: ubuntu-latest\n    steps:\n"


def places(steps: str) -> tuple[str, Script, Env]:
    text = START + steps
    script, env = step_places(text, "a", 1)
    return text, script, env


def test_a_block_script_and_its_env() -> None:
    text, script, env = places(
        "      - name: x\n        env:\n          A: 1 # one\n        run: |\n          echo 1\n\n"
        "          echo 2\n\n      - run: y\n"
    )
    assert text[script.start : script.end] == "          echo 1\n\n          echo 2\n"
    assert script.value == "echo 1\n\necho 2\n"
    assert (script.style, script.indent) == ("|", "          ")
    assert text[env.insert_at :].startswith("        run: |")
    assert (env.indent, env.names, env.exists) == ("          ", ("A",), True)


def test_without_env_it_goes_in_front_of_run() -> None:
    text, script, env = places("      - run: echo 1\n")
    assert text[script.start : script.end] == "echo 1"
    assert script.style == "plain"
    assert text[env.insert_at :].startswith("run: echo 1")
    assert (env.exists, env.key_indent, env.indent) == (False, "        ", "          ")


def test_single_quotes_and_strip() -> None:
    _, script, _ = places("      - run: 'echo ''a'''\n")
    assert (script.value, script.style) == ("echo 'a'", "'")
    _, script, _ = places("      - run: |-\n          echo 1\n")
    assert (script.value, script.style) == ("echo 1", "|-")


@pytest.mark.parametrize(
    "steps",
    [
        "      - run: >\n          echo 1\n",  # folded
        "      - run: |+\n          echo 1\n\n",  # keeps empty lines
        "      - run: |2\n            echo 1\n",  # a number for the indent
        '      - run: "echo \\x41"\n',  # escapes
        "      - run: echo 1\n          continued\n",  # a plain text over two lines
        "      - {run: echo 1}\n",  # written in one line
        "      - env: {A: 1}\n        run: echo 1\n",
        "      - env:\n          A: |\n            1\n        run: echo 1\n",
        "      - env: &e\n          A: 1\n        run: echo 1\n      - env: *e\n        run: x\n",
        "      - env: &e\n          A: 1\n        run: echo 1\n",  # shared
        "      - run: &r echo 1\n",
        "      - uses: actions/checkout@v4\n",  # no run
    ],
)
def test_unusual_places_are_refused(steps: str) -> None:
    with pytest.raises((CannotLocate, StopIteration)):
        places(steps)


def test_a_shared_env_is_refused_where_it_is_used() -> None:
    text = (
        START + "      - env: &e\n          A: 1\n        run: x\n      - env: *e\n        run: y\n"
    )
    for number in (1, 2):
        with pytest.raises(CannotLocate, match="shared"):
            step_places(text, "a", number)
