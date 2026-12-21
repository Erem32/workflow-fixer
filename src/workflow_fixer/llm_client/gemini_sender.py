"""Sends one request to Google Gemini. The only code in the project that calls an LLM."""

import httpx2
from google import genai
from google.genai import errors, types

from workflow_fixer.llm_client import settings
from workflow_fixer.llm_client.client import (
    Answer,
    LLMBusy,
    LLMError,
    LLMUnreachable,
    LLMUnusable,
    RequestFields,
)


class GeminiSender:
    """Holds the key and sends with it. Its text never shows the key."""

    def __init__(self, api_key: str, timeout_seconds: float = settings.TIMEOUT_SECONDS) -> None:
        if not api_key.strip():
            raise LLMUnusable("there is no key for Gemini, nothing sent")
        self._api_key = api_key.strip()
        self._timeout = timeout_seconds

    def __repr__(self) -> str:
        return "GeminiSender(api_key=<hidden>)"

    def __call__(self, fields: RequestFields) -> Answer:
        """Ask Gemini and return its complete answer. Anything less raises LLMError."""
        config = types.GenerateContentConfig(
            system_instruction=fields["system"],
            max_output_tokens=fields["max_output_tokens"],
            thinking_config=types.ThinkingConfig(
                thinking_level=types.ThinkingLevel(fields["thinking_level"].upper())
            ),
        )
        if fields["json_schema"] is not None:
            config.response_mime_type = "application/json"
            config.response_json_schema = fields["json_schema"]
        options = types.HttpOptions(
            timeout=int(self._timeout * 1000),
            # One question is one request. Whether to ask again is decided by us, and counted.
            retry_options=types.HttpRetryOptions(attempts=1),
        )
        try:
            # The key is handed in, so no other key or Google Cloud login on this computer is used.
            # vertexai=False: Google's AI Studio, never a paid Google Cloud project.
            with genai.Client(
                api_key=self._api_key, vertexai=False, http_options=options
            ) as client:
                response = client.models.generate_content(
                    model=fields["model"], contents=fields["prompt"], config=config
                )
        except errors.APIError as error:
            # Only the number and Google's short message. Neither contains the key.
            message = f"Gemini answered {error.code}: {error.message}"
            if error.code == 429:
                raise LLMBusy(message, error.code) from None
            if error.code >= 500:
                raise LLMUnreachable(message, error.code) from None
            raise LLMUnusable(message, error.code) from None
        except httpx2.HTTPError as error:
            raise LLMUnreachable(f"Gemini can't be reached: {type(error).__name__}") from None
        return _complete_answer(response)


def _complete_answer(response: types.GenerateContentResponse) -> Answer:
    """Refuse blocked, empty and cut-off answers, so they are never saved."""
    if not response.candidates:
        raise LLMError("Gemini gave no answer: the question was blocked")
    reason = response.candidates[0].finish_reason
    if reason != types.FinishReason.STOP or not response.text:
        raise LLMError(f"Gemini gave no complete answer (finish reason: {reason})")
    return Answer(text=response.text, model_version=response.model_version or "unknown")
