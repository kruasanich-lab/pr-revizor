from __future__ import annotations

from ..config import LlmProvider, Settings
from .base import LlmClient
from .cursor_client import CursorClient
from .openai_client import OpenAiClient


def client_from_settings(settings: Settings) -> LlmClient:
    match settings.llm_provider:
        case LlmProvider.CURSOR:
            return CursorClient.from_settings(settings)
        case LlmProvider.OPENAI:
            return OpenAiClient.from_settings(settings)
