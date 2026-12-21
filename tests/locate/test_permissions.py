"""Where permissions stand, and where an action's `path` goes."""

import pytest

from workflow_fixer.locate import CannotLocate, permissions_place, with_path_place

JOB = "jobs:\n  a:\n    runs-on: x\n"
STEPS = "on: push\njobs:\n  a:\n    runs-on: x\n    steps:\n"


def test_write_all_at_the_top_and_in_a_job() -> None:
    text = "on: push\npermissions:  write-all  # why\n" + JOB + '    permissions: "write-all"\n'
    top, job = permissions_place(text, None), permissions_place(text, "a")
    assert text[top.start : top.end] == "  write-all  # why"
    assert (top.exists, top.comment, top.indent) == (True, "# why", "  ")
    assert text[job.start : job.end] == ' "write-all"'
    assert (job.exists, job.comment, job.indent) == (True, "", "      ")
    assert text[job.key_start :].startswith("permissions")


def test_a_missing_one_goes_in_front_of_the_jobs_and_their_comments() -> None:
    text = "on: push\n# not this one\n\n# about the jobs\n" + JOB
    place = permissions_place(text, None)
    assert place.start == place.end == text.index("# about the jobs")
    assert not place.exists and place.indent == "  "
    first = permissions_place("# first\n" + JOB + "on: push\n", None)
    assert first.start == 0


@pytest.mark.parametrize(
    ("text", "job"),
    [
        ("on: push\npermissions:\n  write-all\n" + JOB, None),
        ("on: push\npermissions: &p write-all\n" + JOB, None),
        ("on: push\n? permissions\n: write-all\n" + JOB, None),
        ("on: push\n'permissions': write-all\n" + JOB, None),
        ("{on: push, jobs: {a: {runs-on: x}}}\n", None),
        ("on: push\njobs: {a: {runs-on: x}}\n", None),
        ("on: push\njobs:\n  a: {permissions: write-all}\n", "a"),
        ("on: push\n" + JOB, "a"),
        ("on: push\n" + JOB, "b"),
        ("on: push\njobs:\n  a: &a\n    permissions: write-all\n  b: *a\n", "a"),
        ("on: push\njobs:\n  a: &a\n    permissions: write-all\n  b: *a\n", "b"),
        ("on: push\nx: &x\n  permissions: write-all\njobs:\n  a:\n    <<: *x\n", "a"),
    ],
)
def test_unusual_places_are_refused(text: str, job: str | None) -> None:
    with pytest.raises(CannotLocate):
        permissions_place(text, job)


def test_the_path_of_a_download() -> None:
    text = (
        STEPS + "      - uses: a/b@v1\n        with:\n          name: r\n          path: out # x\n"
    )
    place = with_path_place(text, "a", 1)
    assert text[place.start : place.end] == place.value == "out"
    assert text[place.uses_start :].startswith("uses: a/b@v1")

    text = STEPS + "      - uses: a/b@v1\n        with:\n          name: r # n\n      - run: x\n"
    place = with_path_place(text, "a", 1)
    assert place.value is None and place.start == place.end
    assert text[place.start :] == "      - run: x\n"
    assert place.indent == "          "


@pytest.mark.parametrize(
    "steps",
    [
        "      - uses: a/b@v1\n",
        "      - uses: a/b@v1\n        with: {name: r}\n",
        "      - uses: a/b@v1\n        with:\n          name: r",  # no line break behind it
        "      - uses: a/b@v1\n        with:\n          name: |\n            r\n",
        "      - uses: a/b@v1\n        with:\n          path: |\n            r\n",
        "      - uses: a/b@v1\n        with:\n          path: &p r\n",
        "      - uses: a/b@v1\n        with: &w\n          name: r\n",
    ],
)
def test_unusual_inputs_are_refused(steps: str) -> None:
    with pytest.raises(CannotLocate):
        with_path_place(STEPS + steps, "a", 1)
