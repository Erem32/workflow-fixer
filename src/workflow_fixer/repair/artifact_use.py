"""Which later steps use the downloaded files, and is that clear? The question decides whether an
artifact repair is possible at all. The repair asks it before anything is sent, the check again.

A later step can use the files in many ways: in a script, as an input of an action, through its
folder. Only scripts can be repaired. If anything else could use them, we report it and stop.
"""

import re
from collections.abc import Mapping
from typing import Any

from workflow_fixer.repair.bash import shell_problem
from workflow_fixer.repair.bash_files import unclear

# The new folder: GitHub's folder for temporary files, and one simple name in it. No `..`, nothing
# deeper, and no `_` in front: GitHub's own folders in there start with one.
FOLDER = re.compile(r"\$\{\{ runner\.temp \}\}/([A-Za-z0-9][A-Za-z0-9_-]{0,39})")

_DOWNLOADS = ("actions/download-artifact@", "dawidd6/action-download-artifact@")
_SIMPLE_PATH = re.compile(r"(?:\./)?[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?")
_LOOKS_LIKE_A_FILE = re.compile(r"/|\.[A-Za-z0-9]{1,8}$")


def old_folder(inputs: Mapping[Any, Any]) -> str | None:
    """Where the files are today, as scripts write it: "" for the workspace itself, or for example
    "reports/". None if that isn't a simple folder in the workspace."""
    path = str(inputs.get("path") or "").strip()
    if path in ("", ".", "./"):
        return ""
    if not _SIMPLE_PATH.fullmatch(path):
        return None
    return path.removeprefix("./").rstrip("/") + "/"


def later_scripts(data: Any, job_id: str, step_index: int) -> dict[int, str]:
    """The scripts behind this step: number of the step -> script."""
    steps = data["jobs"][job_id]["steps"]
    return {
        number: str(step["run"])
        for number, step in enumerate(steps, start=1)
        if number > step_index and "run" in step
    }


def unclear_use(data: Any, job_id: str, step_index: int) -> str | None:
    """Why this download can't be repaired. None means that only clear scripts can use the files."""
    job = data["jobs"][job_id]
    steps = job["steps"]
    download = steps[step_index - 1]
    if not isinstance(download.get("with"), dict):
        return "the download has no inputs"
    if old_folder(download["with"]) is None:
        return "the folder it uses today isn't a simple one"
    if "container" in job:
        return "in a container, the folder for temporary files has two names"
    if sum(str(step.get("uses") or "").lower().startswith(_DOWNLOADS) for step in steps) > 1:
        return "the job downloads more than once, so it isn't clear which files a script means"
    if "working-directory" in _run_defaults(job) or "working-directory" in _run_defaults(data):
        return "the scripts start in another folder"
    for number, step in enumerate(steps, start=1):
        if number <= step_index:
            continue
        if reason := _unclear_step(data, job_id, number, step):
            return f"step {number}: {reason}"
    names = [*_env(data).items(), *_env(job).items()]
    return next((reason for name, value in names if (reason := _file_in(name, value))), None)


def _unclear_step(data: Any, job_id: str, number: int, step: Mapping[Any, Any]) -> str | None:
    if "uses" in step:
        return "an action could use the files too"
    if "working-directory" in step:
        return "its script starts in another folder"
    if "hashfiles" in str(step).lower():
        return "it uses hashFiles"
    for name, value in _env(step).items():
        if reason := _file_in(name, value):
            return reason
    if problem := shell_problem(data, job_id, number):
        return problem
    return unclear(str(step.get("run") or ""))


def _file_in(name: object, value: object) -> str | None:
    text = str(value)
    if "${{" in text or "://" in text or not _LOOKS_LIKE_A_FILE.search(text):
        return None
    return f"the variable {name} looks like the name of a file"


def _env(part: Mapping[Any, Any]) -> dict[Any, Any]:
    env = part.get("env")
    return env if isinstance(env, dict) else {}


def _run_defaults(part: Mapping[Any, Any]) -> dict[Any, Any]:
    defaults = part.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    return run if isinstance(run, dict) else {}
