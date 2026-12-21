import pytest

from workflow_fixer.locate import CannotLocate, place_of_uses
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan


def workflow(step: str) -> str:
    return f"on: push\npermissions: {{}}\njobs:\n  a:\n    steps:\n      - {step}\n"


def locate(text: str) -> list[str]:
    """What stands at each place, with one character on both sides."""
    places = [place_of_uses(text, finding) for finding in scan(parse_workflow_text(text))]
    return [text[place.start - 1 : place.end + 1] for place in places]


@pytest.mark.parametrize(
    ("step", "found"),
    [
        ("uses: a/b@v1", " a/b@v1\n"),
        ("uses: a/b@v1 # why", " a/b@v1 "),
        ("uses: 'a/b@v1'", "'a/b@v1'"),
        ('uses: "a/b@v1"', '"a/b@v1"'),
        ("{uses: a/b@v1}", " a/b@v1}"),
        ("uses: &name a/b@v1", " a/b@v1\n"),
        ('"uses": a/b@v1', " a/b@v1\n"),
        ("uses:\n          a/b@v1", " a/b@v1\n"),
    ],
)
def test_every_normal_way_to_write_it(step: str, found: str) -> None:
    assert locate(workflow(step)) == [found]


def test_windows_line_ends_and_a_byte_order_mark() -> None:
    text = "\ufeff" + workflow("name: ż 🚀\n        uses: a/b@v1").replace("\n", "\r\n")
    assert locate(text) == [" a/b@v1\r"]


def test_a_whole_job() -> None:
    text = "on: push\npermissions: {}\njobs:\n  a:\n    uses: a/b/c.yml@main\n"
    assert locate(text) == [" a/b/c.yml@main\n"]


def test_two_jobs_share_their_steps() -> None:
    text = workflow("uses: a/b@v1").replace("steps:", "steps: &s") + "  b:\n    steps: *s\n"
    assert locate(text) == [" a/b@v1\n"] * 2


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (workflow("uses: >-\n          a/b@v1"), "unusual"),
        (workflow('uses: "a/b\\x40v1"'), "unusual"),
        (workflow("uses: a/b@v1\n        uses: a/c@v1"), "twice"),
        (workflow("uses: a/b@v1") + "jobs:\n  a:\n    steps: [{uses: a/b@v1}]\n", "twice"),
        (workflow("&x {uses: a/b@v1}") + "      - <<: *x\n", "directly"),
    ],
)
def test_unclear_places_are_refused(text: str, reason: str) -> None:
    with pytest.raises(CannotLocate, match=reason):
        locate(text)
