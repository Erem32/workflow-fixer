import pytest

from workflow_fixer.llm_client import (
    Answer,
    LLMClient,
    LLMError,
    LLMReply,
    LLMRequest,
    NoCallLeft,
    RequestFields,
    settings,
)

QUESTION = LLMRequest(system="Be brief.", prompt="Why is this unsafe?")


class FakeSend:
    """Stands in for the real sender: remembers what it was asked, uses no internet."""

    def __init__(self, error: LLMError | None = None) -> None:
        self.error = error
        self.received: list[RequestFields] = []

    def __call__(self, fields: RequestFields) -> Answer:
        self.received.append(fields)
        if self.error is not None:
            raise self.error
        return Answer(text=f"answer {len(self.received)}", model_version="fake")


class Remembers:
    """Keeps answers in a dictionary instead of PostgreSQL."""

    def __init__(self) -> None:
        self.saved: dict[str, tuple[RequestFields, Answer]] = {}

    def load(self, key: str) -> Answer | None:
        return self.saved[key][1] if key in self.saved else None

    def save(self, key: str, fields: RequestFields, answer: Answer) -> None:
        answer.text.encode("utf-8")  # PostgreSQL refuses the same, with a ValueError
        self.saved[key] = (fields, answer)


class Allows:
    def __init__(self, calls: int = 100) -> None:
        self.left = calls

    def take(self) -> None:
        if self.left <= 0:
            raise NoCallLeft("no call left today, nothing sent")
        self.left -= 1


def test_the_second_ask_uses_the_saved_answer() -> None:
    send = FakeSend()
    client = LLMClient(Remembers(), send, Allows())

    assert client.ask(QUESTION) == LLMReply("answer 1", from_memory=False)
    assert client.ask(QUESTION) == LLMReply("answer 1", from_memory=True)
    assert len(send.received) == 1
    assert client.new_calls == 1


def test_the_question_is_sent_with_the_pinned_settings() -> None:
    send = FakeSend()
    schema = {"type": "object"}

    LLMClient(Remembers(), send, Allows()).ask(
        LLMRequest(system="Be brief.", prompt="Why?", json_schema=schema)
    )

    assert send.received == [
        {
            "model": settings.MODEL,
            "thinking_level": settings.THINKING_LEVEL,
            "max_output_tokens": settings.MAX_OUTPUT_TOKENS,
            "system": "Be brief.",
            "prompt": "Why?",
            "json_schema": {"type": "object"},
        }
    ]


def test_our_budget_stops_new_calls_but_not_saved_answers() -> None:
    send = FakeSend()
    client = LLMClient(Remembers(), send, Allows(calls=1))
    client.ask(QUESTION)

    with pytest.raises(NoCallLeft, match="no call left today"):
        client.ask(LLMRequest(system="Be brief.", prompt="Another question"))

    assert len(send.received) == 1
    assert client.ask(QUESTION).from_memory


def test_one_job_stops_after_its_own_number_of_calls() -> None:
    send = FakeSend()
    client = LLMClient(Remembers(), send, Allows(), max_new_calls=2)
    client.ask(LLMRequest("s", "1"))
    client.ask(LLMRequest("s", "2"))

    with pytest.raises(NoCallLeft, match="2 new calls for this job"):
        client.ask(LLMRequest("s", "3"))

    assert len(send.received) == 2


def test_a_failed_call_is_not_saved_but_counts() -> None:
    memory, budget = Remembers(), Allows(calls=1)
    client = LLMClient(memory, FakeSend(LLMError("no internet")), budget)

    with pytest.raises(LLMError, match="no internet"):
        client.ask(QUESTION)

    assert memory.saved == {}
    with pytest.raises(NoCallLeft):
        client.ask(QUESTION)


def test_half_an_emoji_in_a_question_does_not_crash() -> None:
    send = FakeSend()

    LLMClient(Remembers(), send, Allows()).ask(LLMRequest(system="Be brief.", prompt="a \ud83d b"))

    assert send.received[0]["prompt"] == "a ? b"  # it can't be sent or saved as it is


def test_an_answer_that_cannot_be_saved_is_an_error() -> None:
    client = LLMClient(Remembers(), lambda fields: Answer("\ud83d", "fake"), Allows())

    with pytest.raises(LLMError, match="couldn't be saved"):
        client.ask(QUESTION)
