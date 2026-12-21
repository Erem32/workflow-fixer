import pytest

from workflow_fixer.untrusted_input import Expression, find_expressions
from workflow_fixer.untrusted_input.expressions import names_in


def test_finds_each_expression_in_order_and_marks_the_untrusted_one() -> None:
    text = 'echo "Hi ${{ github.event.pull_request.title }} at ${{ github.sha }}"'

    assert find_expressions(text) == [
        Expression("github.event.pull_request.title", ("github.event.pull_request.title",)),
        Expression("github.sha", ()),
    ]
    assert [e.untrusted for e in find_expressions(text)] == [True, False]


def test_text_without_expressions_gives_nothing() -> None:
    assert find_expressions("pytest -q") == []


@pytest.mark.parametrize(
    "text",
    ["${{github.head_ref}}", "${{   github.head_ref   }}", "${{\n  github.head_ref\n}}"],
)
def test_spaces_and_line_ends_around_the_name_do_not_matter(text: str) -> None:
    assert find_expressions(text) == [Expression("github.head_ref", ("github.head_ref",))]


def test_an_expression_that_is_never_closed_is_not_found() -> None:
    assert find_expressions("echo ${{ github.head_ref") == []


@pytest.mark.parametrize(
    ("inner", "untrusted_names"),
    [
        # A function call: the function's name is skipped, its arguments are read.
        ("format('{0}!', github.event.issue.title)", ("github.event.issue.title",)),
        # `a || b` gives the value of a or of b, so both are read.
        ("github.head_ref || 'main'", ("github.head_ref",)),
        # A name written inside quotes is fixed text, not a value.
        ("format('github.head_ref', github.sha)", ()),
        # The whole event object holds the title, the body and the rest.
        ("toJSON(github.event)", ("github.event",)),
        # [0] is one item of the list, like `*`.
        ("github.event.commits[0].message", ("github.event.commits.*.message",)),
        ("github.event.commits[0].id", ()),
        # Case does not matter to GitHub, so it does not matter here.
        ("GitHub.Head_Ref", ("GitHub.Head_Ref",)),
        # The same name twice is listed once.
        ("github.head_ref || github.head_ref", ("github.head_ref",)),
        # Over-approximation: the result is only true or false, but the title is read.
        ("github.event.issue.title == 'bug'", ("github.event.issue.title",)),
        ("secrets.TOKEN", ()),
        ("true && false || null", ()),
    ],
)
def test_names_read_inside_an_expression(inner: str, untrusted_names: tuple[str, ...]) -> None:
    [expression] = find_expressions(f"${{{{ {inner} }}}}")

    assert expression == Expression(inner, untrusted_names)


def test_a_hostile_file_cannot_keep_the_scan_busy() -> None:
    # As big as the parser allows. Searching again from every `${{` would take minutes.
    assert find_expressions("${{ github.sha }}" + "${{" * 300_000) == [Expression("github.sha", ())]


def test_functions_and_fixed_values_are_no_names() -> None:
    assert names_in("format ('{0}', github.sha) != null || TRUE") == ["github.sha"]
