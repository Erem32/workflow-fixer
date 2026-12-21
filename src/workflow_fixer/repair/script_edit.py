"""Writes new variables and a new script into one step. The AI never writes YAML: this code does.

It changes two places of the text and nothing else: lines are put in behind the last `env` line
(or `env:` itself in front of `run`), and the lines of the script are replaced.
"""

from collections.abc import Sequence

import yaml

from workflow_fixer.locate import Env, Script, newline_of
from workflow_fixer.repair.edit import Edit


class CannotWrite(ValueError):
    """The new values can't be written into this file without changing anything else."""


def step_edits(
    text: str, script: Script, env: Env, added: Sequence[tuple[str, str]], new_script: str
) -> list[Edit]:
    """The edits that give this step the new variables (name, value) and the new script."""
    newline = newline_of(text)
    lines = "".join(f"{env.indent}{name}: {_value(value)}{newline}" for name, value in added)
    if not env.exists:
        lines = f"env:{newline}{lines}{env.key_indent}"
    return [Edit(env.insert_at, env.insert_at, lines), new_script_edit(text, script, new_script)]


def _value(value: str) -> str:
    """Plain if YAML reads it back exactly, otherwise in single quotes."""
    if "\n" in value or "\r" in value:
        raise CannotWrite("a value has more than one line")
    plain = value == value.strip() and "#" not in value
    if plain and _reads_back(value, value):
        return value
    quoted = "'" + value.replace("'", "''") + "'"
    if _reads_back(quoted, value):
        return quoted
    raise CannotWrite("a value can't be written as one line")


def _reads_back(written: str, value: str) -> bool:
    try:
        return bool(yaml.safe_load(f"name: {written}") == {"name": value})
    except yaml.YAMLError:
        return False


def new_script_edit(text: str, script: Script, new_script: str) -> Edit:
    """The edit that puts a new script where the old one stands, written in the same way."""
    if "\r" in new_script:
        raise CannotWrite("the new script has a line break that YAML would change")
    if script.style in ("|", "|-"):
        newline = newline_of(text)
        # The ending is the old one: YAML decides it by the `|` or `|-` above the lines.
        body = new_script.rstrip("\n")
        written = "".join(
            (script.indent + line if line else "") + newline for line in body.split("\n")
        )
        if not text[script.start : script.end].endswith("\n"):
            written = written.removesuffix(newline)
        return Edit(script.start, script.end, written)
    if "\n" in new_script.rstrip("\n"):
        raise CannotWrite("the old script has one line, the new one has more")
    body = new_script.rstrip("\n")
    if script.style == "'":
        return Edit(script.start, script.end, body.replace("'", "''"))
    if body != body.strip() or not _reads_back(body, body):
        raise CannotWrite("the new script can't be written without quotes, the old one had none")
    return Edit(script.start, script.end, body)
