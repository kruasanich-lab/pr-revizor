from pathlib import Path
from typing import Any

import pytest

from ru.kruasanich.pr_reviewer.config import ConfigError, Settings
from ru.kruasanich.pr_reviewer.llm import LlmError
from ru.kruasanich.pr_reviewer.llm.json_http import HttpCallError, HttpTimeoutError
from ru.kruasanich.pr_reviewer.llm.openai_client import (
    LAST_ROUND_REQUEST,
    ChatApi,
    ChatConversation,
    ModelChoice,
    OpenAiClient,
)
from ru.kruasanich.pr_reviewer.llm.repository_tools import RepositoryTools

PRIMARY = "deepseek-ai/DeepSeek-V4-Pro"
FALLBACK = "moonshotai/kimi-k3"


def answer(content: str | None = "done", tool_calls: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content, "reasoning": "thinking aloud"}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 100, "completion_tokens": 10}}


def read_call(path: str, call_id: str = "call-1") -> dict[str, Any]:
    return {"id": call_id, "type": "function", "function": {"name": "read_file", "arguments": f'{{"path": "{path}"}}'}}


class FakeHttp:
    def __init__(self, *outcomes: dict[str, Any] | Exception) -> None:
        self.outcomes = list(outcomes)
        self.bodies: list[dict[str, Any]] = []

    def get(self, path: str, timeout: float) -> Any:
        raise AssertionError("not used")

    def post(self, path: str, body: dict[str, Any], timeout: float) -> Any:
        assert path == "chat/completions"
        self.bodies.append({**body, "messages": [dict(message) for message in body["messages"]]})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def conversation(
    http: FakeHttp,
    workspace: Path | None = None,
    models: tuple[str, ...] = (PRIMARY, FALLBACK),
    max_tool_rounds: int = 5,
    retry_attempts: int = 1,
    params: dict[str, Any] | None = None,
) -> ChatConversation:
    api = ChatApi(http, ModelChoice(models), params or {}, retry_attempts, 0, sleep=lambda _: None)
    tools = RepositoryTools(workspace, timeout_seconds=10) if workspace is not None else None
    return ChatConversation(api, tools, max_tool_rounds, timeout_seconds=60)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "checkout"
    root.mkdir()
    (root / "Calc.kt").write_text("fun div(a: Int, b: Int) = a / b\n", encoding="utf-8")
    return root


def test_answer_without_tool_calls_is_the_reply() -> None:
    http = FakeHttp(answer('{"verdict": "approve"}'))

    reply = conversation(http).send("prompt")

    assert (reply.text, reply.input_tokens, reply.output_tokens) == ('{"verdict": "approve"}', 100, 10)
    assert http.bodies[0]["model"] == PRIMARY
    assert http.bodies[0]["messages"] == [{"role": "user", "content": "prompt"}]


def test_without_workspace_no_tools_are_offered() -> None:
    http = FakeHttp(answer())

    conversation(http).send("prompt")

    assert "tools" not in http.bodies[0]


def test_tool_call_is_answered_with_the_file_and_the_tokens_are_summed(workspace: Path) -> None:
    http = FakeHttp(answer(None, [read_call("Calc.kt")]), answer("b may be zero"))

    reply = conversation(http, workspace).send("prompt")

    assert reply.text == "b may be zero"
    assert (reply.input_tokens, reply.output_tokens) == (200, 20)
    tool_message = http.bodies[1]["messages"][-1]
    assert tool_message == {"role": "tool", "tool_call_id": "call-1", "content": "1\tfun div(a: Int, b: Int) = a / b"}
    assert [tool["function"]["name"] for tool in http.bodies[0]["tools"]] == [
        "read_file",
        "list_directory",
        "find_files",
        "grep",
    ]


def test_reasoning_of_the_model_is_not_sent_back(workspace: Path) -> None:
    http = FakeHttp(answer(None, [read_call("Calc.kt")]), answer())

    conversation(http, workspace).send("prompt")

    assert http.bodies[1]["messages"][1] == {"role": "assistant", "content": "", "tool_calls": [read_call("Calc.kt")]}


def test_after_the_tool_limit_the_model_is_asked_to_answer_without_tools(workspace: Path) -> None:
    http = FakeHttp(
        answer(None, [read_call("Calc.kt")]), answer(None, [read_call("Calc.kt", "call-2")]), answer("final")
    )

    reply = conversation(http, workspace, max_tool_rounds=2).send("prompt")

    assert reply.text == "final"
    assert len(http.bodies) == 3
    assert http.bodies[2]["tool_choice"] == "none"
    assert http.bodies[2]["messages"][-1] == {"role": "user", "content": LAST_ROUND_REQUEST}


def test_answer_without_text_is_an_error() -> None:
    http = FakeHttp(answer("  "))

    with pytest.raises(LlmError, match="ended without a text answer"):
        conversation(http).send("prompt")


def test_rate_limit_is_retried_on_the_same_model() -> None:
    http = FakeHttp(HttpCallError(429, "HTTP 429: slow down"), answer())

    conversation(http, retry_attempts=2).send("prompt")

    assert [body["model"] for body in http.bodies] == [PRIMARY, PRIMARY]


def test_unavailable_model_hands_over_to_the_fallback_for_good() -> None:
    http = FakeHttp(HttpCallError(503, "HTTP 503: overloaded"), answer("first"), answer("second"))
    api = ChatApi(http, ModelChoice((PRIMARY, FALLBACK)), {}, 1, 0, sleep=lambda _: None)

    ChatConversation(api, None, 5, 60).send("one")
    ChatConversation(api, None, 5, 60).send("two")

    assert [body["model"] for body in http.bodies] == [PRIMARY, FALLBACK, FALLBACK]
    assert api.choice.label == f"{FALLBACK} (fallback: {PRIMARY} failed: HTTP 503: overloaded)"


def test_unknown_model_hands_over_to_the_fallback() -> None:
    http = FakeHttp(HttpCallError(404, "HTTP 404: model not found"), answer())

    conversation(http).send("prompt")

    assert [body["model"] for body in http.bodies] == [PRIMARY, FALLBACK]


def test_connection_failure_hands_over_to_the_fallback() -> None:
    http = FakeHttp(HttpCallError(None, "Connection reset by peer"), answer())

    conversation(http).send("prompt")

    assert [body["model"] for body in http.bodies] == [PRIMARY, FALLBACK]


def test_when_every_model_fails_the_last_failure_is_reported() -> None:
    http = FakeHttp(HttpCallError(503, "HTTP 503: a"), HttpCallError(503, "HTTP 503: b"))

    with pytest.raises(LlmError, match=f"No model answered; the last one, {FALLBACK}: HTTP 503: b"):
        conversation(http).send("prompt")


def test_rejected_key_is_not_tried_on_the_fallback() -> None:
    http = FakeHttp(HttpCallError(401, "HTTP 401: bad key"))

    with pytest.raises(LlmError, match="rejected OPENAI_API_KEY"):
        conversation(http).send("prompt")

    assert len(http.bodies) == 1


def test_bad_request_is_not_tried_on_the_fallback() -> None:
    http = FakeHttp(HttpCallError(400, "HTTP 400: context too long"))

    with pytest.raises(LlmError, match="rejected the request: HTTP 400: context too long"):
        conversation(http).send("prompt")

    assert len(http.bodies) == 1


def test_timeout_is_not_repeated_because_the_answer_may_be_paid_for() -> None:
    http = FakeHttp(HttpTimeoutError())

    with pytest.raises(LlmError, match="did not answer within LLM_TIMEOUT_SECONDS"):
        conversation(http, retry_attempts=3).send("prompt")

    assert len(http.bodies) == 1


def test_answer_without_choices_is_an_error() -> None:
    http = FakeHttp({"error": "nothing"})

    with pytest.raises(LlmError, match="answered without a message"):
        conversation(http).send("prompt")


def test_parameters_go_into_the_request_but_cannot_replace_the_model() -> None:
    http = FakeHttp(answer())

    conversation(http, params={"reasoning_effort": "high", "temperature": 0.5, "model": "other"}).send("prompt")

    body = http.bodies[0]
    assert (body["model"], body["reasoning_effort"], body["temperature"]) == (PRIMARY, "high", 0.5)


def settings(tmp_path: Path, **values: Any) -> Settings:
    return Settings(
        home=tmp_path,
        **{
            "LLM_PROVIDER": "openai",
            "OPENAI_BASE_URL": "https://models.example/v1",
            "OPENAI_API_KEY": "secret",
            "OPENAI_MODEL": PRIMARY,
            **values,
        },
    )


def test_client_from_settings_puts_the_fallbacks_after_the_main_model(tmp_path: Path) -> None:
    client = OpenAiClient.from_settings(
        settings(
            tmp_path,
            OPENAI_FALLBACK_MODELS=f"{FALLBACK},{PRIMARY}",
            OPENAI_MODEL_PARAMS="reasoning_effort=high,temperature=0.2",
        )
    )

    assert client.choice.models == (PRIMARY, FALLBACK)
    assert client.params == {"reasoning_effort": "high", "temperature": 0.2}
    assert client.label == f"{PRIMARY}, fallback {FALLBACK} (reasoning_effort=high,temperature=0.2)"


def test_client_needs_the_address_the_key_and_the_model(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="OPENAI_BASE_URL, OPENAI_API_KEY and OPENAI_MODEL"):
        OpenAiClient.from_settings(settings(tmp_path, OPENAI_MODEL=None))
