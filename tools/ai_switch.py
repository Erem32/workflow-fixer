"""Switches the bot's AI on or off in Azure, by a run of the setup job with another command.

    python tools/ai_switch.py on <calls a day>    for example: on 30
    python tools/ai_switch.py off

The setup job is the only one whose database user may change the switch. A deploy never changes it.
The quickest way to stop every pull request instead, with or without AI:
    az containerapp job update -n workflow-fixer-worker -g workflow-fixer --set-env-vars REPAIR_PROJECTS=none
"""  # noqa: E501

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from deploy import SETUP, AzureError, ask_azure_job  # noqa: E402

COMMAND = ["python", "-m", "workflow_fixer.bot.ai_limits"]
WAIT_SECONDS = 600

Ask = Callable[[str, str, Any], Any]


def switch(
    arguments: list[str],
    ask: Ask = ask_azure_job,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> str:
    match arguments:
        case ["on", calls] if calls.isdigit() and 1 <= int(calls) <= 1000:
            pass
        case ["off"]:
            pass
        case _:
            raise SystemExit(__doc__)
    [container] = ask("get", f"/{SETUP}", None)["properties"]["template"]["containers"]
    # The same image and settings, only another command. The settings say where the secrets lie.
    run = {"containers": [{**container, "command": [*COMMAND, *arguments]}]}
    name = (ask("post", f"/{SETUP}/start", run) or {}).get("name")
    if not name:
        raise SystemExit("Azure didn't say which run it started. Look in the portal.")
    end = clock() + WAIT_SECONDS
    while clock() < end:
        runs = ask("get", f"/{SETUP}/executions", None)["value"]
        state = next((r["properties"].get("status") for r in runs if r["name"] == name), None)
        if state == "Succeeded":
            return f"Done: the AI is {' '.join(arguments)}."
        if state in {"Failed", "Stopped", "Degraded"}:
            raise SystemExit(f"The run {name} ended with {state}. Nothing has changed.")
        sleep(5)
    raise SystemExit(f"The run {name} didn't end within {WAIT_SECONDS // 60} minutes.")


if __name__ == "__main__":
    try:
        print(switch(sys.argv[1:]))
    except AzureError as error:
        raise SystemExit(f"Azure refused: {error}") from None
