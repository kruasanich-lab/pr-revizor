import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from cursor_sdk import AuthenticationError, BadRequestError, RateLimitError

from ru.kruasanich.pr_reviewer.config import ConfigError, Settings
from ru.kruasanich.pr_reviewer.llm import LlmError
from ru.kruasanich.pr_reviewer.llm.cursor_client import (
    DENIED_TOOLS,
    READ_ONLY_TOOLS,
    CursorClient,
    _CursorConversation,
    _translate,
)


@dataclass
class FakeUsage:
    input_tokens: int = 1200
    output_tokens: int = 300


@dataclass
class FakeResult:
    status: str = "finished"
    result: str = '{"verdict": "approve"}'
    duration_ms: int = 4200
    usage: FakeUsage | None = field(default_factory=FakeUsage)
    error_code: str | None = None
    error_message: str | None = None


class FakeRun:
    def __init__(self, result: FakeResult, block_seconds: float = 0) -> None:
        self.result = result
        self.block_seconds = block_seconds
        self.cancelled = False

    def wait(self) -> FakeResult:
        deadline = time.monotonic() + self.block_seconds
        while time.monotonic() < deadline and not self.cancelled:
            time.sleep(0.01)
        return FakeResult(status="cancelled") if self.cancelled else self.result

    def cancel(self) -> None:
        self.cancelled = True


class FakeAgent:
    def __init__(self, run: FakeRun) -> None:
        self.run = run
        self.messages: list[str] = []

    def send(self, message: str) -> FakeRun:
        self.messages.append(message)
        return self.run


def test_reply_contains_text_and_usage() -> None:
    agent = FakeAgent(FakeRun(FakeResult()))

    reply = _CursorConversation(agent, timeout_seconds=5, api_key="key").send("prompt")

    assert agent.messages == ["prompt"]
    assert (reply.text, reply.input_tokens, reply.output_tokens, reply.duration_ms) == (
        '{"verdict": "approve"}',
        1200,
        300,
        4200,
    )


def test_run_that_does_not_finish_is_an_error() -> None:
    agent = FakeAgent(FakeRun(FakeResult(status="error")))

    with pytest.raises(LlmError) as raised:
        _CursorConversation(agent, timeout_seconds=5, api_key="key").send("prompt")

    assert str(raised.value) == "The Cursor run ended with status 'error'"


def test_a_failed_run_names_the_code_and_the_message_cursor_gave() -> None:
    failed = FakeResult(status="error", error_code="invalid_argument", error_message="no parameter 'effort'")

    with pytest.raises(LlmError) as raised:
        _CursorConversation(FakeAgent(FakeRun(failed)), timeout_seconds=5, api_key="key").send("prompt")

    assert str(raised.value) == "The Cursor run ended with status 'error': invalid_argument: no parameter 'effort'"


def test_the_reason_of_a_failed_run_hides_the_key() -> None:
    failed = FakeResult(status="error", error_message="rejected crsr_secret")

    with pytest.raises(LlmError) as raised:
        _CursorConversation(FakeAgent(FakeRun(failed)), timeout_seconds=5, api_key="crsr_secret").send("prompt")

    assert str(raised.value) == "The Cursor run ended with status 'error': rejected ***"


def test_slow_run_is_cancelled_after_the_timeout() -> None:
    run = FakeRun(FakeResult(), block_seconds=5)

    with pytest.raises(LlmError, match=r"did not answer within 0\.05 seconds"):
        _CursorConversation(FakeAgent(run), timeout_seconds=0.05, api_key="key").send("prompt")

    assert run.cancelled


class RacingRun(FakeRun):
    """A run that finishes at the very moment the timer fires: cancelling it comes too late."""

    def wait(self) -> FakeResult:
        time.sleep(0.05)
        return self.result


def test_an_answer_that_arrives_as_the_timer_fires_is_used() -> None:
    """The answer is complete and already paid for; losing it to a race would cost a whole run."""
    run = RacingRun(FakeResult())

    reply = _CursorConversation(FakeAgent(run), timeout_seconds=0.01, api_key="key").send("prompt")

    assert run.cancelled
    assert reply.text == '{"verdict": "approve"}'


def test_missing_key_or_model_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="run `pr-reviewer doctor`"):
        CursorClient.from_settings(Settings(home=tmp_path, CURSOR_API_KEY="key"))


def test_client_is_built_from_settings(tmp_path: Path) -> None:
    settings = Settings(home=tmp_path, CURSOR_API_KEY="key", CURSOR_MODEL="composer-2.5", LLM_TIMEOUT_SECONDS=900)

    client = CursorClient.from_settings(settings)

    assert (client.api_key, client.model, client.timeout_seconds) == ("key", "composer-2.5", 900)
    assert client.label == "composer-2.5"


def test_model_parameters_become_the_model_selection(tmp_path: Path) -> None:
    settings = Settings(
        home=tmp_path,
        CURSOR_API_KEY="key",
        CURSOR_MODEL="gpt-5.3-codex",
        CURSOR_MODEL_PARAMS="reasoning=extra-high,fast=false",
    )

    client = CursorClient.from_settings(settings)

    assert client.label == "gpt-5.3-codex (reasoning=extra-high,fast=false)"
    assert client._selection().to_json() == {
        "id": "gpt-5.3-codex",
        "params": [{"id": "reasoning", "value": "extra-high"}, {"id": "fast", "value": "false"}],
    }


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (AuthenticationError("unauthenticated: invalid key crsr_secret"), "Cursor rejected CURSOR_API_KEY"),
        (RateLimitError("slow down"), "Cursor rate limit reached"),
        (BadRequestError("prompt too long for crsr_secret"), "Cursor rejected the request: prompt too long for ***"),
    ],
)
def test_sdk_errors_are_translated_without_the_key(error: Exception, message: str) -> None:
    translated = _translate(error, "crsr_secret")

    assert message in str(translated)
    assert "crsr_secret" not in str(translated)


class FakeSdkAgent:
    def __enter__(self) -> "FakeSdkAgent":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class FakeSdkClient:
    def __init__(self) -> None:
        self.options = None

    def create_agent(self, options: object) -> FakeSdkAgent:
        self.options = options
        return FakeSdkAgent()


@pytest.mark.parametrize(("explore", "allowed"), [(True, list(READ_ONLY_TOOLS)), (False, [])])
def test_the_agent_may_only_read_and_every_write_and_network_tool_is_denied(explore: bool, allowed: list[str]) -> None:
    sdk = FakeSdkClient()
    client = CursorClient("key", "grok-4.6", {}, timeout_seconds=5, request_timeout_seconds=5)

    next(client._agent(sdk, "/workspace", explore))  # type: ignore[arg-type]

    assert sdk.options.tools == allowed
    assert sdk.options.disallowed_tools == list(DENIED_TOOLS)
    assert {"edit", "delete", "shell", "webFetch", "webSearch", "mcp"} <= set(DENIED_TOOLS)
    assert not {name for name in DENIED_TOOLS if name.startswith("pi")}
