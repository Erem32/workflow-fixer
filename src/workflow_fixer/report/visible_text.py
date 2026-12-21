"""Makes text from a workflow safe to print.

Names and scripts in a workflow may be written by an attacker. A line break in one
could fake a line of our report, such as "Findings: none", and a control character
could clear the screen or hide what is printed.
"""


def visible(line: str) -> str:
    """The same line, with line breaks as spaces and other invisible characters as `?`."""
    return "".join(char if char.isprintable() else " " if char.isspace() else "?" for char in line)
