"""Configuration loading.

Values come from a dotenv file and from process environment variables; the environment wins.
The dotenv file is never exported to ``os.environ``, and secrets passed as environment variables
are removed from it after loading: child processes, including the Cursor SDK bridge that can run
model-driven tools, must not inherit secrets. Subprocesses that need a secret receive it
explicitly.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, MutableMapping
from enum import StrEnum
from pathlib import Path

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

from .errors import ReviewerError
from .models import ReviewEvent

HOME_VARIABLE = "PR_REVIEWER_HOME"
ENV_FILE_VARIABLE = "PR_REVIEWER_ENV_FILE"
DEFAULT_HOME = Path("~/.pr-reviewer")
SECRET_VARIABLES = ("CURSOR_API_KEY", "OPENAI_API_KEY", "GITHUB_TOKEN")


class ConfigError(ReviewerError):
    """The configuration cannot be loaded or is invalid."""


class LlmProvider(StrEnum):
    CURSOR = "cursor"
    OPENAI = "openai"


class Settings(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        hide_input_in_errors=True,
        validate_by_alias=True,
        validate_by_name=True,
    )

    home: Path
    env_file: Path | None = None

    cursor_api_key: SecretStr | None = Field(default=None, alias="CURSOR_API_KEY")
    cursor_model: str | None = Field(default=None, alias="CURSOR_MODEL")
    cursor_model_params: dict[str, str] = Field(default_factory=dict, alias="CURSOR_MODEL_PARAMS")
    """Model parameters such as reasoning effort, from ``name=value`` pairs separated by commas."""

    llm_provider: LlmProvider = Field(default=LlmProvider.CURSOR, alias="LLM_PROVIDER")
    openai_base_url: str | None = Field(default=None, alias="OPENAI_BASE_URL", pattern=r"^https?://\S+$")
    openai_api_key: SecretStr | None = Field(default=None, alias="OPENAI_API_KEY")
    openai_model: str | None = Field(default=None, alias="OPENAI_MODEL")
    openai_fallback_models: tuple[str, ...] = Field(default=(), alias="OPENAI_FALLBACK_MODELS")
    openai_model_params: dict[str, str] = Field(default_factory=dict, alias="OPENAI_MODEL_PARAMS")
    openai_max_tool_rounds: int = Field(default=40, ge=1, alias="OPENAI_MAX_TOOL_ROUNDS")

    github_host: str = Field(default="github.com", alias="GITHUB_HOST", pattern=r"^[A-Za-z0-9.-]+$")
    github_token: SecretStr | None = Field(default=None, alias="GITHUB_TOKEN")

    review_language: str = Field(default="Russian", alias="REVIEW_LANGUAGE", min_length=1)
    review_event: ReviewEvent = Field(default=ReviewEvent.COMMENT, alias="REVIEW_EVENT")
    """How a review published on the lines is submitted; ``auto`` follows the verdict."""
    min_confidence: float = Field(default=0.5, ge=0, le=1, alias="MIN_CONFIDENCE")
    """Drop findings the model itself rates below this; it is not told the number, so it is honest."""
    max_diff_chars: int = Field(default=120_000, gt=0, alias="MAX_DIFF_CHARS")
    max_context_chars: int = Field(default=180_000, gt=0, alias="MAX_CONTEXT_CHARS")
    run_local_checks: bool = Field(default=False, alias="RUN_LOCAL_CHECKS")
    verify_findings: bool = Field(default=True, alias="VERIFY_FINDINGS")
    """Read the pull request a second time in a new conversation, without the first reasoning."""
    explore_repository: bool = Field(default=True, alias="EXPLORE_REPOSITORY")
    """Let the model read the repository at the head commit with read-only tools."""
    check_tasks: tuple[str, ...] = Field(default=("check", "detekt", "ktlintCheck"), alias="CHECK_TASKS", min_length=1)
    check_timeout_seconds: float = Field(default=1800, gt=0, alias="CHECK_TIMEOUT_SECONDS")
    gradle_offline: bool = Field(default=False, alias="GRADLE_OFFLINE")

    llm_timeout_seconds: float = Field(default=600, gt=0, alias="LLM_TIMEOUT_SECONDS")
    command_timeout_seconds: float = Field(default=60, gt=0, alias="COMMAND_TIMEOUT_SECONDS")
    fetch_timeout_seconds: float = Field(default=300, gt=0, alias="FETCH_TIMEOUT_SECONDS")
    retry_attempts: int = Field(default=3, ge=1, alias="RETRY_ATTEMPTS")
    """Attempts for calls that failed with a rate limit or a network error."""
    retry_delay_seconds: float = Field(default=5, ge=0, alias="RETRY_DELAY_SECONDS")

    repository_path: Path = Field(default=Path(), alias="REPOSITORY_PATH")
    reports_dir: Path = Field(default=Path("reports"), alias="REPORTS_DIR")
    cache_dir: Path = Field(default=Path("cache"), alias="CACHE_DIR")
    cases_file: Path = Field(default=Path("cases.json"), alias="CASES_FILE")
    """Pull requests whose defects are known, used by `eval`; it names real code, so it lives here."""

    skills_dir: Path | None = Field(default=None, alias="SKILLS_DIR")
    skills: tuple[str, ...] = Field(default=(), alias="SKILLS")
    """Skill names to use; empty means every skill in ``skills_dir``."""

    @field_validator("skills", "check_tasks", "openai_fallback_models", mode="before")
    @classmethod
    def _split_names(cls, value: object) -> object:
        names = value.split(",") if isinstance(value, str) else value
        if isinstance(names, (list, tuple)):
            return tuple(name.strip() for name in names if isinstance(name, str) and name.strip())
        return value

    @field_validator("check_tasks")
    @classmethod
    def _validate_task_names(cls, tasks: tuple[str, ...]) -> tuple[str, ...]:
        # Task names only: a value starting with "-" would be a Gradle option such as --init-script.
        invalid = [task for task in tasks if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_:.-]*", task)]
        if invalid:
            raise ValueError(f"invalid Gradle task names: {', '.join(invalid)}")
        return tasks

    @field_validator("cursor_model_params", "openai_model_params", mode="before")
    @classmethod
    def _parse_model_params(cls, value: object) -> object:
        pairs = value.split(",") if isinstance(value, str) else value
        if not isinstance(pairs, (list, tuple)):
            return value
        params: dict[str, str] = {}
        for pair in (item.strip() for item in pairs if isinstance(item, str) and item.strip()):
            name, separator, parameter_value = pair.partition("=")
            if not separator or not name.strip() or not parameter_value.strip():
                raise ValueError(f"expected name=value, got '{pair}'")
            params[name.strip()] = parameter_value.strip()
        return params

    @model_validator(mode="after")
    def _skills_need_directory(self) -> Settings:
        if self.skills and self.skills_dir is None:
            raise ValueError("SKILLS requires SKILLS_DIR")
        return self


_VARIABLES = tuple(field.alias for field in Settings.model_fields.values() if field.alias)


def load_settings(
    env_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, object] | None = None,
) -> Settings:
    """Load settings from the dotenv file, ``environ`` (``os.environ`` by default) and ``overrides``.

    ``overrides`` are keyed by variable name (``MAX_DIFF_CHARS``) and win over both; ``None``
    values are ignored. They carry command line options.

    The dotenv file is taken from ``env_file``, then ``$PR_REVIEWER_ENV_FILE``, then
    ``$PR_REVIEWER_HOME/.env``. A ``.env`` in the working directory is never read: the tool runs
    inside the reviewed repository, which may have its own unrelated ``.env``.
    """
    environ = os.environ if environ is None else environ
    home = Path(environ.get(HOME_VARIABLE) or DEFAULT_HOME).expanduser()
    resolved_env_file = _resolve_env_file(env_file, environ, home)
    file_values = dotenv_values(resolved_env_file) if resolved_env_file else {}
    values: dict[str, object] = {
        name: value for name in _VARIABLES if (value := environ.get(name) or file_values.get(name))
    }
    values.update({name: value for name, value in (overrides or {}).items() if value is not None})
    unknown = sorted(set(values) - set(_VARIABLES))
    if unknown:
        raise ConfigError(f"Unknown settings: {', '.join(unknown)}")
    try:
        settings = Settings.model_validate({"home": home, "env_file": resolved_env_file, **values})
    except ValidationError as error:
        raise ConfigError(_describe(error)) from None
    return settings.model_copy(
        update={
            "repository_path": settings.repository_path.expanduser().resolve(),
            "reports_dir": home / settings.reports_dir.expanduser(),
            "cache_dir": home / settings.cache_dir.expanduser(),
            "cases_file": home / settings.cases_file.expanduser(),
            "skills_dir": settings.skills_dir.expanduser().resolve() if settings.skills_dir else None,
        }
    )


def remove_secrets_from_environment(environ: MutableMapping[str, str] | None = None) -> None:
    """Remove secret variables from ``environ`` (``os.environ`` by default) once settings are loaded."""
    environ = os.environ if environ is None else environ
    for name in SECRET_VARIABLES:
        environ.pop(name, None)


def _resolve_env_file(env_file: Path | None, environ: Mapping[str, str], home: Path) -> Path | None:
    explicit = env_file or (Path(value) if (value := environ.get(ENV_FILE_VARIABLE)) else None)
    if explicit is not None:
        path = explicit.expanduser()
        if not path.is_file():
            raise ConfigError(f"Environment file not found: {path}")
        return path
    default = home / ".env"
    return default if default.is_file() else None


def _describe(error: ValidationError) -> str:
    problems = "; ".join(f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}" for item in error.errors())
    return f"Invalid configuration: {problems}"
