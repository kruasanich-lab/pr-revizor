"""Provider-independent LLM interface.

A conversation keeps the context of earlier messages, so a retry after an invalid answer sends
only the correction instead of the whole prompt again.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from ..errors import ReviewerError


class LlmError(ReviewerError):
    """The model call failed. The message is safe to show to the user."""


@dataclass(frozen=True)
class LlmReply:
    text: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: int = 0


class Conversation(Protocol):
    def send(self, message: str) -> LlmReply: ...


class LlmClient(Protocol):
    @property
    def label(self) -> str:
        """The model and its parameters, for reports."""
        ...

    def conversation(self, workspace: Path | None = None) -> AbstractContextManager[Conversation]:
        """A conversation. With ``workspace``, the model may read that directory with its tools."""
        ...
