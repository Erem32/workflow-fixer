"""Rule: a secret must not end up where others can read it without GitHub hiding it.

GitHub replaces every secret's value in the log by `***`, so printing one is usually
harmless. Two things get past that: a value taken out of a JSON secret, which GitHub does
not know as a secret of its own, and a file in an uploaded artifact, where nothing is hidden.
"""

import re
from collections.abc import Iterable

from workflow_fixer.models import Finding, Severity, Step, Workflow
from workflow_fixer.untrusted_input import Expression, find_expressions

RULE_ID = "secret-exposure"
UPLOAD = "actions/upload-artifact@"
# How the message about a file begins. `locate` tells the two kinds of findings apart by it.
WRITES = "writes a secret"

# `secrets` as the start of a name: in `secrets.X`, not in `needs.secrets.result`.
_SECRET = re.compile(r"(?<![\w.-])secrets\b", re.IGNORECASE)
_JSON_SECRET = re.compile(r"\bfromJSON\(\s*secrets\b", re.IGNORECASE)
# $NAME or ${NAME} in a shell script.
_VARIABLE = re.compile(r"\$\{?(\w+)")
# `> file`, `>> file` or `tee`. Not `2>&1`, /dev/null or GitHub's own files such as
# $GITHUB_ENV, because none of those is a file that gets uploaded.
WRITES_FILE = re.compile(r""">>?(?![&>])\s*(?!"?\$\{?GITHUB_|/dev/)["'\w$~./]|\btee\b""")


def check_secret_exposure(workflow: Workflow) -> list[Finding]:
    """Return one finding for every place that lets a secret out."""
    findings: list[Finding] = []
    if _reads_json_secret(workflow.env.values()):
        findings.append(_json_finding())
    for job in workflow.jobs:
        if _reads_json_secret(job.env.values()):
            findings.append(_json_finding(job.id))
        uploads = [step.index for step in job.steps if _is_upload(step)]
        for step in job.steps:
            if _reads_json_secret([step.run or "", *step.env.values(), *step.with_.values()]):
                findings.append(_json_finding(job.id, step.index))
            # An upload before this step cannot contain what this step writes.
            later_uploads = [index for index in uploads if index > step.index]
            # The step's own env: wins over the job's, and the job's over the workflow's.
            names = _secrets_written(step.run or "", {**workflow.env, **job.env, **step.env})
            if later_uploads and names:
                findings.append(_file_finding(names, later_uploads[0], job.id, step.index))
    return findings


def _reads_json_secret(texts: Iterable[str]) -> bool:
    return any(reads_json_secret(found) for text in texts for found in find_expressions(text))


def reads_json_secret(expression: Expression) -> bool:
    return _JSON_SECRET.search(expression.text) is not None


def _is_upload(step: Step) -> bool:
    return (step.uses or "").lower().startswith(UPLOAD)


def _secrets_written(script: str, env: dict[str, str]) -> list[str]:
    """The secrets a script uses, if it also writes a file. We do not follow which goes where."""
    if not WRITES_FILE.search(script):
        return []
    pasted = _secrets_in(script)
    variables = [name for name in _VARIABLE.findall(script) if _secrets_in(env.get(name, ""))]
    return list(dict.fromkeys(pasted + variables))


def _secrets_in(text: str) -> list[str]:
    return [expr.text for expr in find_expressions(text) if _SECRET.search(expr.text)]


def _json_finding(job_id: str | None = None, step_index: int | None = None) -> Finding:
    return _finding(
        "takes a value out of a JSON secret with fromJSON; GitHub hides only the whole secret in "
        "the log, so this value can be read there; store it as its own secret",
        job_id,
        step_index,
    )


def _file_finding(names: list[str], upload: int, job_id: str, step_index: int) -> Finding:
    return _finding(
        # "if": we do not compare the file's path with the upload's.
        f"{WRITES} ({' and '.join(names)}) to a file and step {upload} uploads an "
        "artifact; if the file is in it, everyone who can read the repository can download the "
        "secret; keep the secret out of the file",
        job_id,
        step_index,
    )


def _finding(message: str, job_id: str | None, step_index: int | None) -> Finding:
    # Medium: how bad it is depends on who can read the repository, which the file does not say.
    return Finding(RULE_ID, Severity.MEDIUM, message, job_id, step_index)
