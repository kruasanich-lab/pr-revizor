from pathlib import Path

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.llm.clients import client_from_settings
from ru.kruasanich.pr_reviewer.llm.cursor_client import CursorClient
from ru.kruasanich.pr_reviewer.llm.openai_client import OpenAiClient


def test_cursor_is_the_default_provider(tmp_path: Path) -> None:
    settings = Settings(home=tmp_path, CURSOR_API_KEY="cursor-secret", CURSOR_MODEL="composer-2.5")

    assert isinstance(client_from_settings(settings), CursorClient)


def test_openai_provider_builds_the_openai_client(tmp_path: Path) -> None:
    settings = Settings(
        home=tmp_path,
        LLM_PROVIDER="openai",
        OPENAI_BASE_URL="https://models.example/v1",
        OPENAI_API_KEY="openai-secret",
        OPENAI_MODEL="deepseek-ai/DeepSeek-V4-Pro",
    )

    assert isinstance(client_from_settings(settings), OpenAiClient)
