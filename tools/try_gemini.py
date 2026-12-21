"""Repairs the examples for the AI with the real Gemini, here, and shows the result.

    python tools/try_gemini.py [--calls N] [--sent FILE] [--timeout SECONDS] [--only EXAMPLE ...]

The key comes from the file that `tools/bot_secrets.py gemini` wrote. It is never printed. At most
N calls are made for all examples together (6 if not given), and nothing is saved. With --sent,
everything that went to Google is written into FILE, so it can be searched for secrets.

It says whether the result is the same as our own good example. For `report-into-workspace` it never
is: the good example also checks a number, and our check refuses every added command.
"""

import argparse
import difflib
import json
import sys
import time
from pathlib import Path

import yaml

from workflow_fixer.bot.ai_limits import Pace
from workflow_fixer.llm_client import Answer, LLMClient, LLMError, NoCallLeft, RequestFields
from workflow_fixer.llm_client.gemini_sender import GeminiSender
from workflow_fixer.parser import parse_workflow_text
from workflow_fixer.pipeline import scan
from workflow_fixer.repair import AI_KINDS, RepairRefused, repair_with_ai

EXAMPLES = Path(__file__).parents[1] / "tests" / "examples"
KEY = Path.home() / ".workflow-fixer" / "gemini-key"


class _Remembers:
    def __init__(self) -> None:
        self.saved: dict[str, Answer] = {}

    def load(self, key: str) -> Answer | None:
        return self.saved.get(key)

    def save(self, key: str, fields: RequestFields, answer: Answer) -> None:
        self.saved[key] = answer


class _Allows:
    def __init__(self, calls: int) -> None:
        self.left = calls

    def take(self) -> None:
        if self.left <= 0:
            raise NoCallLeft("no call left for this try")
        self.left -= 1


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    options.add_argument("--calls", type=int, default=6)
    options.add_argument("--sent", type=Path)
    options.add_argument("--timeout", type=float, default=60.0)
    options.add_argument("--only", nargs="+", help="folders of examples, e.g. issue-title-in-run")
    arguments = options.parse_args()
    try:
        key = KEY.read_text(encoding="ascii").strip()
    except OSError:
        raise SystemExit("No key: start `python tools/bot_secrets.py gemini` first.") from None

    gemini = GeminiSender(key, arguments.timeout)
    sent: list[RequestFields] = []
    pace = Pace()  # as in the bot

    def send(fields: RequestFields) -> Answer:
        pace.wait()
        sent.append(fields)
        started = time.monotonic()
        try:
            answer = gemini(fields)
        except LLMError as error:
            print(f"  call {len(sent)}: {error} after {time.monotonic() - started:.1f} s")
            raise
        print(f"  call {len(sent)}: answered after {time.monotonic() - started:.1f} s")
        return answer

    client = LLMClient(_Remembers(), send, _Allows(arguments.calls), max_new_calls=arguments.calls)
    good = True
    for bad in sorted(EXAMPLES.glob("*/*/bad/.github/workflows/*.yml")):
        name = f"{bad.parts[-5]}/{bad.name}"
        kind = AI_KINDS.get(bad.parts[-6])
        if kind is None or (arguments.only and bad.parts[-5] not in arguments.only):
            continue
        before = bad.read_text(encoding="utf-8")
        if not any(
            finding.rule_id == kind.rule_id for finding in scan(parse_workflow_text(before))
        ):
            continue  # the other file of an example with two
        try:
            repair = repair_with_ai(kind, before, f".github/workflows/{bad.name}", client)
        except LLMError as error:
            print(f"{name}: stopped, {error}")
            good = False
            break
        except RepairRefused as error:
            print(f"{name}: refused by our check")
            for reason in error.reasons:
                print(f"  {reason}")
            good = False
            continue
        if not repair.places:
            print(f"{name}: not repaired", *(f"\n  {p}" for p in repair.problems))
            good = False
            continue
        wanted = (bad.parents[3] / "good" / ".github" / "workflows" / bad.name).read_text("utf-8")
        same = yaml.safe_load(repair.after) == yaml.safe_load(wanted)
        for place in repair.places:
            added = ", ".join(f"{name}: {value}" for name, value in place.added)
            print(f"{name}: job {place.job}, step {place.step}: {added}, tries: {place.tries}")
        print(f"  passes our check: yes. Same as the good example: {'yes' if same else 'no'}")
        sys.stdout.writelines(
            "  " + line
            for line in difflib.unified_diff(
                before.splitlines(True), repair.after.splitlines(True), "before", "after", n=1
            )
        )
    print(f"Calls to Gemini: {client.new_calls}")
    if arguments.sent:
        arguments.sent.write_text("\n".join(json.dumps(fields) for fields in sent), "utf-8")
    if not good:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
