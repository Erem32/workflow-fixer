"""Uses Google's own response and error types, but never its internet connection."""

from typing import Any

import httpx2
import pytest
from google import genai
from google.genai import errors, types

from workflow_fixer.llm_client import (
    Answer,
    LLMBusy,
    LLMError,
    LLMRequest,
    LLMUnreachable,
    LLMUnusable,
    request_fields,
)
from workflow_fixer.llm_client.gemini_sender import GeminiSender

FIELDS = request_fields(LLMRequest(system="Be brief.", prompt="Why?"))
KEY = "made-up-key-for-the-tests"


class FakeGemini:
    """Stands in for `genai.Client`: gives back, or raises, what the test chose."""

    def __init__(self, result: types.GenerateContentResponse | Exception) -> None:
        self.result = result
        self.models = self  # so that client.models.generate_content works
        self.options: dict[str, Any] = {}
        self.sent: dict[str, Any] = {}

    def __call__(self, **options: Any) -> "FakeGemini":
        self.options = options
        return self

    def __enter__(self) -> "FakeGemini":
        return self

    def __exit__(self, *error: object) -> None:
        pass

    def generate_content(self, **sent: Any) -> types.GenerateContentResponse:
        self.sent = sent
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def response(reason: str, text: str) -> types.GenerateContentResponse:
    content = types.Content(parts=[types.Part(text=text)])
    candidate = types.Candidate(content=content, finish_reason=types.FinishReason(reason))
    return types.GenerateContentResponse(candidates=[candidate], model_version="gemini-x-001")


def use(monkeypatch: pytest.MonkeyPatch, fake: FakeGemini) -> None:
    monkeypatch.setattr(genai, "Client", fake)


def test_a_complete_answer_is_returned(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGemini(response("STOP", "Because."))
    use(monkeypatch, fake)

    assert GeminiSender(KEY)(FIELDS) == Answer(text="Because.", model_version="gemini-x-001")
    assert fake.options["api_key"] == KEY
    assert fake.options["vertexai"] is False  # never a paid Google Cloud project
    assert fake.options["http_options"].retry_options.attempts == 1  # one call, one request
    assert (fake.sent["model"], fake.sent["contents"]) == (FIELDS["model"], "Why?")
    assert fake.sent["config"].system_instruction == "Be brief."
    assert fake.sent["config"].thinking_config.thinking_level == types.ThinkingLevel.LOW
    assert fake.sent["config"].response_mime_type is None


def test_a_schema_forces_json(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGemini(response("STOP", "{}"))
    use(monkeypatch, fake)
    schema = {"type": "object", "properties": {"run": {"type": "string"}}}

    GeminiSender(KEY)(request_fields(LLMRequest("s", "p", json_schema=schema)))

    assert fake.sent["config"].response_mime_type == "application/json"
    assert fake.sent["config"].response_json_schema == schema


def test_without_a_key_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGemini(response("STOP", "Because."))
    use(monkeypatch, fake)

    with pytest.raises(LLMUnusable, match="no key"):
        GeminiSender("  \n")

    assert fake.sent == {}


def test_the_key_is_never_shown() -> None:
    sender = GeminiSender(KEY)

    assert KEY not in repr(sender) and KEY not in str(sender)


@pytest.mark.parametrize(
    ("result", "kind", "message"),
    [
        (response("MAX_TOKENS", "Because it"), LLMError, "MAX_TOKENS"),  # cut off halfway
        (response("SAFETY", ""), LLMError, "SAFETY"),
        (response("STOP", ""), LLMError, "no complete answer"),
        (types.GenerateContentResponse(candidates=None), LLMError, "blocked"),
        (errors.ClientError(429, {"error": {"message": "quota used up"}}), LLMBusy, "429"),
        (errors.ClientError(400, {"error": {"message": "API key not valid"}}), LLMUnusable, "400"),
        (errors.ServerError(503, {"error": {"message": "overloaded"}}), LLMUnreachable, "503"),
        (httpx2.ConnectError("no internet"), LLMUnreachable, "can't be reached"),
        (httpx2.ReadTimeout("too slow"), LLMUnreachable, "can't be reached"),
    ],
)
def test_every_failure_becomes_an_llm_error(
    monkeypatch: pytest.MonkeyPatch,
    result: types.GenerateContentResponse | Exception,
    kind: type[LLMError],
    message: str,
) -> None:
    use(monkeypatch, FakeGemini(result))

    with pytest.raises(kind, match=message) as caught:
        GeminiSender(KEY)(FIELDS)

    assert KEY not in str(caught.value)
    assert caught.value.code == (int(message) if message.isdigit() else None)
