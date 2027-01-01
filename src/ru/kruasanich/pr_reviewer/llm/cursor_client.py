"""LLM access through the Cursor SDK.

Without a workspace the agent gets no tools (``tools=[]``), so the model can only answer with
text, and the bridge runs in an empty temporary directory. With one, the model may read that
directory through ``read``, ``grep``, ``glob`` and ``ls``: it is a throwaway worktree of the head
commit. Writing, editing and running commands stay denied in both cases, because the reviewed
code is untrusted input.
"""

from __future__ import annotations

import tempfile
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from cursor_sdk import (
    Agent,
    AgentOptions,
    AuthenticationError,
    BadRequestError,
    Bridge,
    Client,
    CursorAgentError,
    LocalAgentOptions,
    ModelParameterValue,
    ModelSelection,
    NetworkError,
    RateLimitError,
)

from ..config import ConfigError, Settings
from ..cursor_api import format_params
from ..retry import with_retries
from .base import LlmError, LlmReply

READ_ONLY_TOOLS = ("read", "grep", "glob", "ls")
"""Built-in tools that only look at the workspace."""

DENIED_TOOLS = (
    "edit",
    "delete",
    "shell",
    "execute",
    "writeShellStdin",
    "computerUse",
    "fetch",
    "webFetch",
    "webSearch",
    "mcp",
)
"""Denied explicitly as well: a deny wins over the allowed list, whatever a name comes to mean.

Cursor rejects a name it does not know: the earlier ``piBash``, ``piEdit`` and ``piWrite`` made every
request fail. Add a name only after a real run accepted it."""


@dataclass(frozen=True)
class CursorClient:
    api_key: str
    model: str
    model_params: Mapping[str, str]
    timeout_seconds: float
    request_timeout_seconds: float
    retry_attempts: int = 1
    retry_delay_seconds: float = 0

    @classmethod
    def from_settings(cls, settings: Settings) -> CursorClient:
        if settings.cursor_api_key is None or settings.cursor_model is None:
            raise ConfigError("CURSOR_API_KEY and CURSOR_MODEL must be set; run `pr-reviewer doctor`")
        return cls(
            api_key=settings.cursor_api_key.get_secret_value(),
            model=settings.cursor_model,
            model_params=dict(settings.cursor_model_params),
            timeout_seconds=settings.llm_timeout_seconds,
            request_timeout_seconds=settings.command_timeout_seconds,
            retry_attempts=settings.retry_attempts,
            retry_delay_seconds=settings.retry_delay_seconds,
        )

    @property
    def label(self) -> str:
        return f"{self.model} ({format_params(self.model_params)})" if self.model_params else self.model

    def _selection(self) -> ModelSelection:
        return ModelSelection(
            id=self.model,
            params=tuple(ModelParameterValue(id=name, value=value) for name, value in self.model_params.items()),
        )

    @contextmanager
    def conversation(self, workspace: Path | None = None) -> Iterator[_CursorConversation]:
        """Without ``workspace`` the model gets no tools at all; with one, it may read that tree."""
        try:
            with tempfile.TemporaryDirectory(prefix="pr-reviewer-") as empty:
                directory = str(workspace) if workspace is not None else empty
                with (
                    Bridge.launch(workspace=directory) as bridge,
                    Client(
                        bridge.endpoint,
                        unary_timeout=self.request_timeout_seconds,
                        stream_timeout=self.timeout_seconds,
                    ) as client,
                ):
                    yield from self._agent(client, directory, workspace is not None)
        except CursorAgentError as error:
            raise _translate(error, self.api_key) from None

    def _agent(self, client: Client, directory: str, explore: bool) -> Iterator[_CursorConversation]:
        agent = client.create_agent(
            AgentOptions(
                model=self._selection(),
                api_key=self.api_key,
                tools=list(READ_ONLY_TOOLS) if explore else [],
                disallowed_tools=list(DENIED_TOOLS),
                local=LocalAgentOptions(cwd=directory),
            )
        )
        with agent:
            yield _CursorConversation(
                agent, self.timeout_seconds, self.api_key, self.retry_attempts, self.retry_delay_seconds
            )


@dataclass
class _CursorConversation:
    agent: Agent
    timeout_seconds: float
    api_key: str
    retry_attempts: int = 1
    retry_delay_seconds: float = 0

    def send(self, message: str) -> LlmReply:
        """A rate limit is waited out; every other failure is reported at once."""
        return with_retries(lambda: self._send(message), RateLimitError, self.retry_attempts, self.retry_delay_seconds)

    def _send(self, message: str) -> LlmReply:
        run = self.agent.send(message)
        timed_out = threading.Event()

        def cancel() -> None:
            timed_out.set()
            with suppress(CursorAgentError):  # the run may have finished in the meantime
                run.cancel()

        # The SDK has no overall deadline for a run; cancel it from a timer.
        timer = threading.Timer(self.timeout_seconds, cancel)
        timer.daemon = True
        timer.start()
        try:
            result = run.wait()
        finally:
            timer.cancel()
        # A finished run is used even when the timer fired while it was finishing: the answer is
        # complete and already paid for, and raising here would throw it away over a race.
        if result.status != "finished":
            if timed_out.is_set():
                raise LlmError(
                    f"The model did not answer within {self.timeout_seconds:g} seconds (LLM_TIMEOUT_SECONDS)"
                )
            raise LlmError(f"The Cursor run ended with status '{result.status}'{_reason(result, self.api_key)}")
        usage = result.usage
        return LlmReply(
            text=result.result,
            input_tokens=usage.input_tokens if usage else None,
            output_tokens=usage.output_tokens if usage else None,
            duration_ms=result.duration_ms,
        )


def _reason(result: object, api_key: str) -> str:
    details = (getattr(result, "error_code", None), getattr(result, "error_message", None))
    reason = ": ".join(str(detail) for detail in details if detail)
    return f": {reason}".replace(api_key, "***") if reason else ""


_UNKNOWN_MODEL = "Cannot use this model"


def _translate(error: CursorAgentError, api_key: str) -> LlmError:
    detail = str(error).replace(api_key, "***")
    if isinstance(error, AuthenticationError):
        return LlmError("Cursor rejected CURSOR_API_KEY")
    if isinstance(error, RateLimitError):
        return LlmError("Cursor rate limit reached; retry later")
    if isinstance(error, NetworkError):
        return LlmError(f"Cannot reach Cursor: {detail}")
    if isinstance(error, BadRequestError):
        if _UNKNOWN_MODEL in detail:
            return LlmError(
                f"Cursor rejected the request: {detail}\n"
                "Reasoning effort, thinking and context size are model parameters, not parts of the id: "
                "set CURSOR_MODEL to the base id and put the rest into CURSOR_MODEL_PARAMS "
                "(for example reasoning=extra-high), then check it with `pr-reviewer doctor`."
            )
        return LlmError(f"Cursor rejected the request: {detail}")
    return LlmError(f"Cursor SDK error ({type(error).__name__}): {detail}")
