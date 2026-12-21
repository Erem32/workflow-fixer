"""Makes a JSON report small enough to be saved, and says what was left out."""

import json
from typing import Any

MAX_TEXT = 500  # characters of one text, once the report is too big
_WORST_FIRST = {"high": 0, "medium": 1, "low": 2}

# Room for the numbers in "shortened". No report has more problems than this.
_MANY = 9_999_999


def fit_report(report: str, max_bytes: int) -> dict[str, Any]:
    """The report from `json_report` as data, with at most `max_bytes` as UTF-8 JSON.

    If it is too big, long texts are cut and the most serious problems are kept. The new field
    `shortened` then says how many problems, workflows and errors are missing.
    """
    data: dict[str, Any] = _storable(json.loads(report))
    if size(data) <= max_bytes:
        return data

    data = _cut(data)
    left = max_bytes - size(_put_together(data, set(), set(), set(), (_MANY, _MANY, _MANY)))
    workflows: set[int] = set()
    findings: set[tuple[int, int]] = set()
    errors: set[int] = set()

    def has_room(piece: Any, extra: int = 0) -> bool:
        nonlocal left
        needed = size(piece) + 1 + extra  # 1 for the comma
        if needed > left:
            return False
        left -= needed
        return True

    # The most serious problems first, each together with its workflow. Then what couldn't be
    # checked, then the workflows without problems.
    for _, number, place, finding in sorted(
        (_WORST_FIRST[finding["severity"]], number, place, finding)
        for number, workflow in enumerate(data["workflows"])
        for place, finding in enumerate(workflow["findings"])
    ):
        new = 0 if number in workflows else size(data["workflows"][number] | {"findings": []}) + 1
        if has_room(finding, new):
            workflows.add(number)
            findings.add((number, place))
    errors.update(number for number, error in enumerate(data["errors"]) if has_room(error))
    for number, workflow in enumerate(data["workflows"]):
        if not workflow["findings"] and has_room(workflow):
            workflows.add(number)

    missing = (
        sum(len(workflow["findings"]) for workflow in data["workflows"]) - len(findings),
        len(data["workflows"]) - len(workflows),
        len(data["errors"]) - len(errors),
    )
    return _put_together(data, workflows, findings, errors, missing)


def size(data: Any) -> int:
    """Counted as the scheduler does it: bytes, without spaces, and `ż` as 2 bytes."""
    return len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())


def _put_together(
    data: dict[str, Any],
    workflows: set[int],
    findings: set[tuple[int, int]],
    errors: set[int],
    missing: tuple[int, int, int],
) -> dict[str, Any]:
    """The report with only the chosen parts, in their old order."""
    return data | {
        "workflows": [
            workflow
            | {
                "findings": [
                    finding
                    for place, finding in enumerate(workflow["findings"])
                    if (number, place) in findings
                ]
            }
            for number, workflow in enumerate(data["workflows"])
            if number in workflows
        ],
        "errors": [error for number, error in enumerate(data["errors"]) if number in errors],
        "shortened": {
            "findings_left_out": missing[0],
            "workflows_left_out": missing[1],
            "errors_left_out": missing[2],
        },
    }


def _storable(value: Any) -> Any:
    """PostgreSQL can't store the character NUL or half a character. Both become `�`."""
    if isinstance(value, str):
        return (
            value.replace("\x00", "\ufffd")
            .encode("utf-16", "surrogatepass")
            .decode("utf-16", "replace")
        )
    if isinstance(value, list):
        return [_storable(item) for item in value]
    if isinstance(value, dict):
        return {key: _storable(item) for key, item in value.items()}
    return value


def _cut(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[: MAX_TEXT - 3] + "..."
    if isinstance(value, list):
        return [_cut(item) for item in value]
    if isinstance(value, dict):
        return {key: _cut(item) for key, item in value.items()}
    return value
