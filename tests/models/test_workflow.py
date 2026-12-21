from dataclasses import FrozenInstanceError

import pytest

from workflow_fixer.models import Finding, Severity, Step


def test_step_label_prefers_name_then_action_then_script() -> None:
    assert Step(index=1, name="Install", run="pip install .").label == "Install"
    assert Step(index=1, uses="actions/checkout@v4").label == "actions/checkout@v4"
    assert Step(index=1, run="echo one\necho two").label == "run: echo one"
    assert Step(index=3).label == "step 3"
    assert Step(index=3, run="  \n").label == "run: "  # only spaces: no first line to show


def test_nothing_can_be_changed_afterwards() -> None:
    step = Step(index=1, run="pytest")
    finding = Finding("some-rule", Severity.LOW, "why")

    with pytest.raises(FrozenInstanceError):
        step.run = "rm -rf /"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        finding.severity = Severity.HIGH  # type: ignore[misc]
