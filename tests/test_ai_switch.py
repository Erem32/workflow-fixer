"""Switching the AI in Azure, with a made-up Azure. Nothing reaches the internet."""

import runpy
from pathlib import Path
from typing import Any

import pytest

TOOL = runpy.run_path(str(Path(__file__).parents[1] / "tools" / "ai_switch.py"))
CONTAINER = {
    "name": "setup",
    "image": "madeupregistry.azurecr.io/workflow-fixer:abc",
    "command": ["python", "-m", "workflow_fixer.bot.database"],
    "env": [{"name": "DATABASE_URL", "secretRef": "database-setup"}],
}


class MadeUpAzure:
    def __init__(self, ends: list[str]) -> None:
        self.ends = ends
        self.started: list[Any] = []

    def __call__(self, method: str, path: str, body: Any) -> Any:
        if (method, path) == ("get", "/workflow-fixer-setup"):
            return {"properties": {"template": {"containers": [CONTAINER]}}}
        if (method, path) == ("post", "/workflow-fixer-setup/start"):
            self.started.append(body)
            return {"name": "workflow-fixer-setup-x1"}
        assert (method, path) == ("get", "/workflow-fixer-setup/executions")
        return {
            "value": [
                {"name": "workflow-fixer-setup-x1", "properties": {"status": self.ends.pop(0)}}
            ]
        }


def test_on_runs_the_setup_job_with_the_switch_command() -> None:
    azure = MadeUpAzure(["Running", "Succeeded"])
    assert TOOL["switch"](["on", "30"], azure, lambda _: None) == "Done: the AI is on 30."
    [run] = azure.started
    assert run == {
        "containers": [
            {**CONTAINER, "command": ["python", "-m", "workflow_fixer.bot.ai_limits", "on", "30"]}
        ]
    }


def test_a_failed_run_is_said() -> None:
    with pytest.raises(SystemExit, match="ended with Failed. Nothing has changed"):
        TOOL["switch"](["off"], MadeUpAzure(["Failed"]), lambda _: None)


@pytest.mark.parametrize(
    "arguments", [[], ["on"], ["on", "0"], ["on", "1001"], ["on", "x"], ["of"]]
)
def test_wrong_words_start_nothing(arguments: list[str]) -> None:
    azure = MadeUpAzure([])
    with pytest.raises(SystemExit, match="python tools/ai_switch.py"):
        TOOL["switch"](arguments, azure, lambda _: None)
    assert azure.started == []
