"""Answers a question from the saved answers, or sends it if there is none yet."""

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict

from workflow_fixer.llm_client import settings


class LLMError(Exception):
    """No answer. The message says why, in words a person can act on. `code` is the number of
    Google's error, for example 503, if there was one."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class LLMBusy(LLMError):
    """Google's own limit is reached for now. Later it works again."""


class LLMUnreachable(LLMError):
    """No connection, or Google had a problem. Trying later can help."""


class LLMUnusable(LLMError):
    """Google refused the question, for example because the key is wrong. Again won't help."""


class NoCallLeft(LLMError):
    """Our own limit says no. Nothing was sent."""


class SwitchedOff(NoCallLeft):
    """Somebody has switched the AI off."""


class UsedUpToday(NoCallLeft):
    """Today's calls are used up. Tomorrow there are new ones."""


@dataclass(frozen=True)
class LLMRequest:
    """One question: the standing instructions, the question, and the shape of the answer."""

    system: str
    prompt: str
    # A JSON schema. With it, the model must answer with JSON of this shape.
    json_schema: Mapping[str, Any] | None = field(default=None, hash=False)


@dataclass(frozen=True)
class LLMReply:
    """The answer, and whether it was a saved one."""

    text: str
    from_memory: bool


@dataclass(frozen=True)
class Answer:
    """What the LLM sent back: the text, and the exact model version that wrote it."""

    text: str
    model_version: str


class RequestFields(TypedDict):
    """Everything that can change the answer. This is what gets sent, and what gets hashed."""

    model: str
    thinking_level: str
    max_output_tokens: int
    system: str
    prompt: str
    json_schema: dict[str, Any] | None


# Sends one request and returns the answer, or raises LLMError.
Send = Callable[[RequestFields], Answer]


class Memory(Protocol):
    """Where answers are kept. The bot keeps them in PostgreSQL."""

    def load(self, key: str) -> Answer | None: ...

    def save(self, key: str, fields: RequestFields, answer: Answer) -> None: ...


class Budget(Protocol):
    """Allows one more call, or raises NoCallLeft. Called once before every new call."""

    def take(self) -> None: ...


def request_fields(request: LLMRequest) -> RequestFields:
    """Add the pinned settings to the question."""
    return RequestFields(
        model=settings.MODEL,
        thinking_level=settings.THINKING_LEVEL,
        max_output_tokens=settings.MAX_OUTPUT_TOKENS,
        system=_storable(request.system),
        prompt=_storable(request.prompt),
        json_schema=dict(request.json_schema) if request.json_schema is not None else None,
    )


def question_key(fields: RequestFields) -> str:
    """The question's fingerprint: 64 characters, the same for the same question."""
    as_text = json.dumps(fields, sort_keys=True)
    return hashlib.sha256(as_text.encode("utf-8")).hexdigest()


def _storable(text: str) -> str:
    """The same text, with `?` for half an emoji (`"\\ud83d"` in YAML), which UTF-8 can't hold."""
    return text.encode("utf-8", errors="replace").decode("utf-8")


class LLMClient:
    """Asks through `send`, saves each answer in `memory`, asks `budget` before each new call."""

    def __init__(
        self,
        memory: Memory,
        send: Send,
        budget: Budget,
        max_new_calls: int = settings.MAX_NEW_CALLS,
    ) -> None:
        self._memory = memory
        self._send = send
        self._budget = budget
        self._max_new_calls = max_new_calls
        self.new_calls = 0

    def ask(self, request: LLMRequest) -> LLMReply:
        """The saved answer if there is one, else a new one. Raises LLMError if neither works."""
        fields = request_fields(request)
        key = question_key(fields)
        saved = self._memory.load(key)
        if saved is not None:
            return LLMReply(saved.text, from_memory=True)

        if self.new_calls >= self._max_new_calls:
            raise NoCallLeft(f"limit of {self._max_new_calls} new calls for this job, nothing sent")
        self._budget.take()  # raises NoCallLeft
        self.new_calls += 1  # counted before sending: a failed call can use up quota too
        answer = self._send(fields)
        try:
            self._memory.save(key, fields, answer)
        except ValueError as error:  # text that UTF-8 can't hold
            # An answer we can't save would be different on the next run, so we don't use it.
            raise LLMError(f"the answer couldn't be saved: {error}") from error
        return LLMReply(answer.text, from_memory=False)
