import pytest

from workflow_fixer.repair.edit import Edit, apply


def test_changes_only_the_given_places() -> None:
    edits = [Edit(9, 14, "3"), Edit(0, 3, "1"), Edit(3, 3, "!")]
    assert apply("one two\r\nthree", edits) == "1! two\r\n3"


def test_the_same_edit_twice_is_one_edit() -> None:
    assert apply("ab", [Edit(1, 1, "-"), Edit(1, 1, "-")]) == "a-b"


@pytest.mark.parametrize(
    "edits", [[Edit(0, 2, "x"), Edit(1, 3, "y")], [Edit(2, 4, "x")], [Edit(2, 1, "x")]]
)
def test_impossible_edits_are_refused(edits: list[Edit]) -> None:
    with pytest.raises(ValueError, match="overlap"):
        apply("abc", edits)
