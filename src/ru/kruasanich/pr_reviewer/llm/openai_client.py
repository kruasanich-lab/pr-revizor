from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum, auto
from pathlib import Path
from typing import Any

from ..config import ConfigError, Settings
from ..retry import with_retries
from .base import LlmError, LlmReply
from .json_http import HttpCallError, HttpTimeoutError, JsonHttp, JsonTransport
from .repository_tools import SCHEMAS, RepositoryTools

COMPLETIONS = "chat/completions"
LAST_ROUND_REQUEST = (
    "The limit of tool calls is reached. Answer now with what you have read, in the format asked for, "
    "without calling tools."
)
_RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})
_NEXT_MODEL_STATUSES = frozenset({404, 408})
REASON_CHARS = 200
_REJECTED_KEY_STATUSES = frozenset({401, 403})

type Message = dict[str, Any]


class Tools(Enum):
    ABSENT = auto()
    OFFERED = auto()
    WITHHELD = auto()


class _UnavailableError(Exception):
    pass


class _RetryableError(_UnavailableError):
    pass


@dataclass
class ModelChoice:
    models: tuple[str, ...]
    index: int = 0
    reason: str | None = None

    @property
    def current(self) -> str:
        return self.models[self.index]

    def advance(self, reason: str) -> bool:
        if self.index + 1 >= len(self.models):
            return False
        self.reason = f"{self.current} failed: {reason[:REASON_CHARS]}"
        self.index += 1
        return True

    @property
    def label(self) -> str:
        if self.reason is None:
            fallbacks = f", fallback {', '.join(self.models[1:])}" if len(self.models) > 1 else ""
            return f"{self.current}{fallbacks}"
        return f"{self.current} (fallback: {self.reason})"


@dataclass(frozen=True)
class _Answer:
    message: Message
    input_tokens: int | None
    output_tokens: int | None

    @property
    def text(self) -> str:
        content = self.message.get("content")
        return content if isinstance(content, str) else ""

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        calls = self.message.get("tool_calls")
        return [call for call in calls if isinstance(call, dict)] if isinstance(calls, list) else []


@dataclass(frozen=True)
class ChatApi:
    http: JsonTransport
    choice: ModelChoice
    params: Mapping[str, Any]
    retry_attempts: int = 1
    retry_delay_seconds: float = 0
    sleep: Callable[[float], None] = time.sleep

    def complete(self, messages: list[Message], tools: Tools, deadline: float) -> _Answer:
        while True:
            try:
                return with_retries(
                    lambda: self._attempt(messages, tools, deadline),
                    _RetryableError,
                    self.retry_attempts,
                    self.retry_delay_seconds,
                    self.sleep,
                )
            except _UnavailableError as unavailable:
                if not self.choice.advance(str(unavailable)):
                    raise LlmError(f"No model answered; the last one, {self.choice.current}: {unavailable}") from None

    def _attempt(self, messages: list[Message], tools: Tools, deadline: float) -> _Answer:
        left = deadline - time.monotonic()
        if left <= 0:
            raise LlmError("The model did not answer within LLM_TIMEOUT_SECONDS")
        try:
            body = self.http.post(COMPLETIONS, self._body(messages, tools), left)
        except HttpTimeoutError:
            raise LlmError(f"{self.choice.current} did not answer within LLM_TIMEOUT_SECONDS") from None
        except HttpCallError as failure:
            raise _classified(failure) from None
        return _answer(body)

    def _body(self, messages: list[Message], tools: Tools) -> dict[str, Any]:
        body: dict[str, Any] = {**self.params, "model": self.choice.current, "messages": messages}
        if tools is not Tools.ABSENT:
            body["tools"] = list(SCHEMAS)
        if tools is Tools.WITHHELD:
            body["tool_choice"] = "none"
        return body


def _classified(failure: HttpCallError) -> Exception:
    if failure.status in _REJECTED_KEY_STATUSES:
        return LlmError(f"The provider rejected OPENAI_API_KEY: {failure.detail}")
    if failure.status is None or failure.status in _RETRYABLE_STATUSES:
        return _RetryableError(failure.detail)
    if failure.status in _NEXT_MODEL_STATUSES:
        return _UnavailableError(failure.detail)
    return LlmError(f"The provider rejected the request: {failure.detail}")


def _answer(body: Any) -> _Answer:
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise LlmError(f"The provider answered without a message: {str(body)[:300]}") from None
    if not isinstance(message, dict):
        raise LlmError("The provider answered with a message that is not an object")
    usage = body.get("usage") if isinstance(body, dict) else None
    usage = usage if isinstance(usage, dict) else {}
    kept: Message = {"role": "assistant", "content": message.get("content") or ""}
    if message.get("tool_calls"):
        kept["tool_calls"] = message["tool_calls"]
    return _Answer(kept, _count(usage.get("prompt_tokens")), _count(usage.get("completion_tokens")))


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass
class ChatConversation:
    api: ChatApi
    tools: RepositoryTools | None
    max_tool_rounds: int
    timeout_seconds: float
    messages: list[Message] = field(default_factory=list)

    def send(self, message: str) -> LlmReply:
        started = time.monotonic()
        deadline = started + self.timeout_seconds
        self.messages.append({"role": "user", "content": message})
        answers = self._rounds(deadline)
        final = answers[-1]
        if not final.text.strip():
            raise LlmError(f"{self.api.choice.current} ended without a text answer")
        return LlmReply(
            text=final.text,
            input_tokens=_sum(answer.input_tokens for answer in answers),
            output_tokens=_sum(answer.output_tokens for answer in answers),
            duration_ms=int((time.monotonic() - started) * 1000),
        )

    def _rounds(self, deadline: float) -> list[_Answer]:
        answers: list[_Answer] = []
        for _ in range(self.max_tool_rounds):
            answer = self._ask(deadline, Tools.ABSENT if self.tools is None else Tools.OFFERED)
            answers.append(answer)
            if not answer.tool_calls or self.tools is None:
                return answers
            self.messages.extend(_results(self.tools, answer.tool_calls))
        self.messages.append({"role": "user", "content": LAST_ROUND_REQUEST})
        answers.append(self._ask(deadline, Tools.WITHHELD))
        return answers

    def _ask(self, deadline: float, tools: Tools) -> _Answer:
        answer = self.api.complete(self.messages, tools, deadline)
        self.messages.append(answer.message)
        return answer


def _results(tools: RepositoryTools, calls: list[dict[str, Any]]) -> list[Message]:
    results: list[Message] = []
    for call in calls:
        declared = call.get("function")
        function: dict[str, Any] = declared if isinstance(declared, dict) else {}
        name = str(function.get("name", ""))
        arguments = function.get("arguments")
        output = tools.call(name, arguments if isinstance(arguments, str) else json.dumps(arguments or {}))
        results.append({"role": "tool", "tool_call_id": str(call.get("id", "")), "content": output})
    return results


def _sum(values: Iterator[int | None]) -> int | None:
    known = [value for value in values if value is not None]
    return sum(known) if known else None


def parse_param(value: str) -> Any:
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


@dataclass(frozen=True)
class OpenAiClient:
    http: JsonTransport
    choice: ModelChoice
    params: Mapping[str, Any]
    timeout_seconds: float
    tool_timeout_seconds: float
    max_tool_rounds: int = 40
    retry_attempts: int = 1
    retry_delay_seconds: float = 0

    @classmethod
    def from_settings(cls, settings: Settings) -> OpenAiClient:
        if settings.openai_base_url is None or settings.openai_api_key is None or settings.openai_model is None:
            raise ConfigError(
                "OPENAI_BASE_URL, OPENAI_API_KEY and OPENAI_MODEL must be set for LLM_PROVIDER=openai; "
                "run `pr-reviewer doctor`"
            )
        models = (settings.openai_model, *(m for m in settings.openai_fallback_models if m != settings.openai_model))
        return cls(
            http=JsonHttp(settings.openai_base_url, settings.openai_api_key.get_secret_value()),
            choice=ModelChoice(models),
            params={name: parse_param(value) for name, value in settings.openai_model_params.items()},
            timeout_seconds=settings.llm_timeout_seconds,
            tool_timeout_seconds=settings.command_timeout_seconds,
            max_tool_rounds=settings.openai_max_tool_rounds,
            retry_attempts=settings.retry_attempts,
            retry_delay_seconds=settings.retry_delay_seconds,
        )

    @property
    def label(self) -> str:
        params = ",".join(f"{name}={value}" for name, value in self.params.items())
        return f"{self.choice.label} ({params})" if params else self.choice.label

    @contextmanager
    def conversation(self, workspace: Path | None = None) -> Iterator[ChatConversation]:
        api = ChatApi(self.http, self.choice, self.params, self.retry_attempts, self.retry_delay_seconds)
        tools = RepositoryTools(workspace, self.tool_timeout_seconds) if workspace is not None else None
        yield ChatConversation(api, tools, self.max_tool_rounds, self.timeout_seconds)
