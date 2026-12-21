"""A made-up Gemini for the tests: it gives prepared answers and records every question."""

import json
from collections.abc import Sequence

from workflow_fixer.llm_client import (
    Answer,
    LLMClient,
    LLMError,
    NoCallLeft,
    RequestFields,
)


class MadeUpGemini:
    """Answers in the given order. An LLMError in the list is raised instead."""

    def __init__(self, answers: Sequence[str | LLMError] = ()) -> None:
        self.answers = list(answers)
        self.questions: list[RequestFields] = []

    def __call__(self, fields: RequestFields) -> Answer:
        self.questions.append(fields)
        if not self.answers:
            raise AssertionError("the made-up Gemini has no answer left")
        answer = self.answers.pop(0)
        if isinstance(answer, LLMError):
            raise answer
        return Answer(answer, "gemini-made-up-001")

    @property
    def sent(self) -> str:
        """Everything that would have left for Google, as one text."""
        return "\n".join(json.dumps(fields) for fields in self.questions)


class Remembers:
    """Keeps answers in a dictionary instead of PostgreSQL."""

    def __init__(self) -> None:
        self.saved: dict[str, Answer] = {}

    def load(self, key: str) -> Answer | None:
        return self.saved.get(key)

    def save(self, key: str, fields: RequestFields, answer: Answer) -> None:
        self.saved[key] = answer


class Allows:
    """Allows `calls` calls, then raises `then`."""

    def __init__(self, calls: int = 100, then: NoCallLeft | None = None) -> None:
        self.left = calls
        self.then = then or NoCallLeft("no call left")

    def take(self) -> None:
        if self.left <= 0:
            raise self.then
        self.left -= 1


def client_with(
    *answers: str | LLMError, memory: Remembers | None = None, budget: Allows | None = None
) -> tuple[LLMClient, MadeUpGemini]:
    gemini = MadeUpGemini(answers)
    return LLMClient(memory or Remembers(), gemini, budget or Allows()), gemini


def answer(run: str, **env: str) -> str:
    """The JSON the AI is asked for."""
    return json.dumps({"env": [{"name": k, "value": v} for k, v in env.items()], "run": run})
