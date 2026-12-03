"""Environment and configuration checks behind ``pr-reviewer doctor``."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .checks import DOCKER_SOCKET, JDK_DIRECTORY, installed_jdks
from .config import LlmProvider, Settings
from .cursor_api import ModelInfo, format_params
from .cursor_api import list_models as list_cursor_models
from .github_env import github_environment
from .llm.json_http import HttpCallError, HttpTimeoutError, JsonHttp, JsonTransport
from .local_repository import find_local_repository
from .process import CommandResult, CommandRunner, run_command
from .skills import SkillError, load_skills

MIN_PYTHON = (3, 12)

type ModelLister = Callable[[str, float], list[ModelInfo]]
type OpenAiModelLister = Callable[[JsonTransport, float], list[str]]


def list_openai_models(http: JsonTransport, timeout: float) -> list[str]:
    body = http.get("models", timeout)
    entries = body.get("data") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        raise HttpCallError(None, "the model list has no 'data' array")
    return sorted(str(entry["id"]) for entry in entries if isinstance(entry, dict) and "id" in entry)


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str


@dataclass(frozen=True)
class Doctor:
    settings: Settings
    run: CommandRunner = run_command
    list_models: ModelLister = list_cursor_models
    list_openai: OpenAiModelLister = list_openai_models
    python_version: tuple[int, int] = (sys.version_info.major, sys.version_info.minor)

    def run_checks(self) -> list[CheckResult]:
        repository, root = self._repository()
        return [
            self._python(),
            self._tool("git", ["git", "--version"]),
            self._tool("gh", ["gh", "--version"]),
            self._github_auth(),
            self._env_file(),
            *(self._openai() if self.settings.llm_provider is LlmProvider.OPENAI else self._cursor()),
            self._skills(),
            *([self._jdks(), self._docker_socket()] if self.settings.run_local_checks else []),
            repository,
            self._gradle_wrapper(root),
        ]

    def _jdks(self) -> CheckResult:
        jdks = installed_jdks()
        if not jdks:
            return CheckResult("jdk", Status.FAIL, f"no JDKs in {JDK_DIRECTORY}; use the pr-reviewer:checks image")
        return CheckResult("jdk", Status.OK, ", ".join(path.name for path in jdks))

    def _docker_socket(self) -> CheckResult:
        if not os.access(DOCKER_SOCKET, os.R_OK | os.W_OK):
            detail = "no Docker socket: tests with Testcontainers fail as environment failures; see CHECKS_DOCKER"
            return CheckResult("docker for tests", Status.WARN, detail)
        return CheckResult("docker for tests", Status.OK, f"{DOCKER_SOCKET} is available to Testcontainers")

    def _skills(self) -> CheckResult:
        directory = self.settings.skills_dir
        if directory is None:
            return CheckResult("skills", Status.WARN, "SKILLS_DIR is not set; reviews run without project rules")
        try:
            skills = load_skills(directory, self.settings.skills)
        except SkillError as error:
            return CheckResult("skills", Status.FAIL, str(error))
        if not skills:
            return CheckResult("skills", Status.WARN, f"no */SKILL.md files in {directory}")
        size = sum(len(skill.body) for skill in skills)
        names = ", ".join(skill.name for skill in skills)
        return CheckResult("skills", Status.OK, f"{len(skills)} from {directory}: {names} ({size} chars)")

    def _python(self) -> CheckResult:
        version = ".".join(map(str, self.python_version))
        if self.python_version >= MIN_PYTHON:
            return CheckResult("python", Status.OK, version)
        required = ".".join(map(str, MIN_PYTHON))
        return CheckResult("python", Status.FAIL, f"{version}, but {required} or newer is required")

    def _tool(self, name: str, args: list[str]) -> CheckResult:
        result = self._command(args)
        if result.ok:
            return CheckResult(name, Status.OK, next(iter(result.stdout.splitlines()), "available"))
        return CheckResult(name, Status.FAIL, result.error or f"`{' '.join(args)}` exited with {result.returncode}")

    def _github_auth(self) -> CheckResult:
        host = self.settings.github_host
        source = "GITHUB_TOKEN" if self.settings.github_token is not None else "gh login"
        # The command output is deliberately not shown: it describes the token.
        result = self._command(["gh", "auth", "status", "--hostname", host], env=github_environment(self.settings))
        if result.ok:
            return CheckResult("gh auth", Status.OK, f"authenticated on {host} via {source}")
        reason = result.error or f"not authenticated via {source}"
        return CheckResult("gh auth", Status.FAIL, f"{reason}; set GITHUB_TOKEN or run `gh auth login`")

    def _env_file(self) -> CheckResult:
        if self.settings.env_file is not None:
            return CheckResult(".env", Status.OK, str(self.settings.env_file))
        expected = self.settings.home / ".env"
        return CheckResult(".env", Status.WARN, f"not found at {expected}; only environment variables are used")

    def _openai(self) -> list[CheckResult]:
        settings = self.settings
        if settings.openai_base_url is None or settings.openai_api_key is None:
            return [CheckResult("openai api key", Status.FAIL, "OPENAI_BASE_URL and OPENAI_API_KEY must be set")]
        http = JsonHttp(settings.openai_base_url, settings.openai_api_key.get_secret_value())
        try:
            models = self.list_openai(http, settings.command_timeout_seconds)
        except HttpTimeoutError:
            return [self._openai_failure("no answer within COMMAND_TIMEOUT_SECONDS")]
        except HttpCallError as failure:
            return [self._openai_failure(failure.detail)]
        accepted = f"accepted by {settings.openai_base_url}, {len(models)} models available"
        return [CheckResult("openai api key", Status.OK, accepted), self._openai_models(models)]

    def _openai_failure(self, detail: str) -> CheckResult:
        return CheckResult("openai api key", Status.FAIL, f"{self.settings.openai_base_url}: {detail}")

    def _openai_models(self, models: list[str]) -> CheckResult:
        primary = self.settings.openai_model
        if primary is None:
            return CheckResult("openai model", Status.FAIL, "OPENAI_MODEL is not set")
        wanted = (primary, *self.settings.openai_fallback_models)
        missing = [model for model in wanted if model not in models]
        if missing:
            return CheckResult("openai model", Status.FAIL, f"not in the model list: {', '.join(missing)}")
        fallbacks = ", ".join(self.settings.openai_fallback_models) or "none"
        params = format_params(self.settings.openai_model_params) or "none"
        return CheckResult("openai model", Status.OK, f"{primary}; fallback: {fallbacks}; parameters: {params}")

    def _cursor(self) -> list[CheckResult]:
        if self.settings.cursor_api_key is None:
            return [CheckResult("cursor api key", Status.FAIL, "CURSOR_API_KEY is not set")]
        secret = self.settings.cursor_api_key.get_secret_value()
        try:
            models = self.list_models(secret, self.settings.command_timeout_seconds)
        except Exception as error:  # the SDK raises many error types; each one means the check failed
            detail = f"{type(error).__name__}: {error}".replace(secret, "***")
            return [CheckResult("cursor api key", Status.FAIL, f"Cursor API call failed: {detail}")]
        return [
            CheckResult("cursor api key", Status.OK, f"accepted, {len(models)} models available"),
            self._cursor_model(models),
        ]

    def _cursor_model(self, models: list[ModelInfo]) -> CheckResult:
        model_id = self.settings.cursor_model
        available = ", ".join(model.id for model in models) or "none"
        if model_id is None:
            return CheckResult("cursor model", Status.FAIL, f"CURSOR_MODEL is not set; available: {available}")
        model = next((model for model in models if model.id == model_id), None)
        if model is None:
            detail = f"'{model_id}' is not available{_parameter_hint(model_id, models)}; available: {available}"
            return CheckResult("cursor model", Status.FAIL, detail)
        params = self.settings.cursor_model_params
        if problem := model.check_params(params):
            return CheckResult("cursor model", Status.FAIL, f"CURSOR_MODEL_PARAMS: {problem}")
        if params:
            return CheckResult("cursor model", Status.OK, f"{model.id} ({format_params(params)})")
        return CheckResult(
            "cursor model", Status.OK, f"{model.id} (default variant; parameters: {model.describe_parameters()})"
        )

    def _repository(self) -> tuple[CheckResult, Path | None]:
        path = self.settings.repository_path
        host = self.settings.github_host
        local = find_local_repository(path, host, self.run, self.settings.command_timeout_seconds)
        if local is None:
            detail = f"{path} is not a git repository; pass --repo or a pull request URL"
            return CheckResult("repository", Status.WARN, detail), None
        if local.name is None:
            detail = f"{local.root} has no origin remote on {host}; pass --repo or a pull request URL"
            return CheckResult("repository", Status.WARN, detail), local.root
        return CheckResult("repository", Status.OK, f"{local.name} ({local.root})"), local.root

    def _gradle_wrapper(self, root: Path | None) -> CheckResult:
        if root is None:
            return CheckResult("gradle wrapper", Status.WARN, "skipped: no local repository")
        wrapper = root / "gradlew"
        if not wrapper.is_file():
            return CheckResult("gradle wrapper", Status.WARN, f"{wrapper} not found; --run-checks is unavailable")
        if not os.access(wrapper, os.X_OK):
            return CheckResult("gradle wrapper", Status.WARN, f"{wrapper} is not executable")
        return CheckResult("gradle wrapper", Status.OK, str(wrapper))

    def _command(self, args: list[str], env: dict[str, str] | None = None) -> CommandResult:
        return self.run(args, timeout=self.settings.command_timeout_seconds, env=env)


def _parameter_hint(model_id: str, models: list[ModelInfo]) -> str:
    """Point ids such as ``gpt-5.3-codex-xhigh`` to the base model and its parameters."""
    base = next((model for model in models if model_id.startswith(f"{model.id}-")), None)
    if base is None:
        return ""
    return f"; options such as reasoning effort go to CURSOR_MODEL_PARAMS: {base.id} has {base.describe_parameters()}"
