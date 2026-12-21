"""Asks an LLM one question, and remembers the answer.

The key is handed in, answers are saved wherever the caller wants (the bot uses PostgreSQL), and
an answer can be forced into JSON.

A shared helper: it knows nothing about workflows or findings. The real sender isn't listed here.
Import it from `llm_client.gemini_sender`, so Google's package is only loaded where it is used.
"""

from workflow_fixer.llm_client.client import (
    Answer,
    Budget,
    LLMBusy,
    LLMClient,
    LLMError,
    LLMReply,
    LLMRequest,
    LLMUnreachable,
    LLMUnusable,
    Memory,
    NoCallLeft,
    RequestFields,
    Send,
    SwitchedOff,
    UsedUpToday,
    question_key,
    request_fields,
)

__all__ = [
    "Answer",
    "Budget",
    "LLMBusy",
    "LLMClient",
    "LLMError",
    "LLMReply",
    "LLMRequest",
    "LLMUnreachable",
    "LLMUnusable",
    "Memory",
    "NoCallLeft",
    "RequestFields",
    "Send",
    "SwitchedOff",
    "UsedUpToday",
    "question_key",
    "request_fields",
]
