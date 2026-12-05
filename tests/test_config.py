import os
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.config import (
    ENV_FILE_VARIABLE,
    HOME_VARIABLE,
    ConfigError,
    LlmProvider,
    load_settings,
    remove_secrets_from_environment,
)


def write_env(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_defaults_are_used_without_env_file(tmp_path: Path) -> None:
    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path)})

    assert settings.env_file is None
    assert settings.cursor_api_key is None
    assert settings.cursor_model is None
    assert settings.github_host == "github.com"
    assert settings.review_language == "Russian"
    assert settings.min_confidence == 0.5
    assert settings.run_local_checks is False
    assert settings.reports_dir == tmp_path / "reports"


def test_env_file_is_read_from_home(tmp_path: Path) -> None:
    env_file = write_env(tmp_path / ".env", "CURSOR_API_KEY=file-key\nCURSOR_MODEL=composer-2.5\n")

    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path)})

    assert settings.env_file == env_file
    assert settings.cursor_api_key is not None
    assert settings.cursor_api_key.get_secret_value() == "file-key"
    assert settings.cursor_model == "composer-2.5"


def test_environment_overrides_env_file(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", "CURSOR_MODEL=from-file\nMIN_CONFIDENCE=0.9\n")

    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path), "CURSOR_MODEL": "from-env"})

    assert settings.cursor_model == "from-env"
    assert settings.min_confidence == 0.9


def test_empty_values_fall_back_to_defaults(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", "CURSOR_API_KEY=\nMIN_CONFIDENCE=\n")

    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path)})

    assert settings.cursor_api_key is None
    assert settings.min_confidence == 0.5


def test_explicit_env_file_takes_precedence(tmp_path: Path) -> None:
    write_env(tmp_path / "home" / ".env", "CURSOR_MODEL=from-home\n")
    explicit = write_env(tmp_path / "custom.env", "CURSOR_MODEL=from-explicit\n")

    settings = load_settings(env_file=explicit, environ={HOME_VARIABLE: str(tmp_path / "home")})

    assert settings.env_file == explicit
    assert settings.cursor_model == "from-explicit"


def test_env_file_variable_is_used(tmp_path: Path) -> None:
    env_file = write_env(tmp_path / "custom.env", "CURSOR_MODEL=from-variable\n")

    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path / "home"), ENV_FILE_VARIABLE: str(env_file)})

    assert settings.cursor_model == "from-variable"


def test_missing_explicit_env_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Environment file not found"):
        load_settings(env_file=tmp_path / "missing.env", environ={HOME_VARIABLE: str(tmp_path)})


def test_env_file_in_working_directory_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repository = tmp_path / "repository"
    write_env(repository / ".env", "CURSOR_API_KEY=repository-key\n")
    monkeypatch.chdir(repository)

    settings = load_settings(environ={HOME_VARIABLE: str(tmp_path / "home")})

    assert settings.cursor_api_key is None


def test_env_file_is_not_exported_to_process_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CURSOR_API_KEY", raising=False)
    write_env(tmp_path / ".env", "CURSOR_API_KEY=file-key\n")

    load_settings(environ={HOME_VARIABLE: str(tmp_path)})

    assert "CURSOR_API_KEY" not in os.environ


def test_invalid_value_error_names_variable_without_value(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", "MIN_CONFIDENCE=7.25\n")

    with pytest.raises(ConfigError) as error:
        load_settings(environ={HOME_VARIABLE: str(tmp_path)})

    assert "MIN_CONFIDENCE" in str(error.value)
    assert "7.25" not in str(error.value)


def test_secrets_are_hidden_in_representation(tmp_path: Path) -> None:
    settings = load_settings(
        environ={HOME_VARIABLE: str(tmp_path), "CURSOR_API_KEY": "cursor-secret", "GITHUB_TOKEN": "github-secret"}
    )

    for text in (repr(settings), str(settings)):
        assert "cursor-secret" not in text
        assert "github-secret" not in text


def test_secrets_are_removed_from_environment() -> None:
    environ = {
        "CURSOR_API_KEY": "cursor-secret",
        "OPENAI_API_KEY": "openai-secret",
        "GITHUB_TOKEN": "github-secret",
        "HOME": "/home/reviewer",
    }

    remove_secrets_from_environment(environ)

    assert environ == {"HOME": "/home/reviewer"}


def test_skill_names_are_split_from_comma_separated_value(tmp_path: Path) -> None:
    settings = load_settings(
        environ={HOME_VARIABLE: str(tmp_path), "SKILLS_DIR": str(tmp_path), "SKILLS": " pr-review, ,kotlin-clean-code "}
    )

    assert settings.skills == ("pr-review", "kotlin-clean-code")
    assert settings.skills_dir == tmp_path.resolve()


def test_model_params_are_parsed_from_pairs(tmp_path: Path) -> None:
    settings = load_settings(
        environ={HOME_VARIABLE: str(tmp_path), "CURSOR_MODEL_PARAMS": " thinking=true, effort = xhigh ,"},
        overrides={},
    )

    assert settings.cursor_model_params == {"thinking": "true", "effort": "xhigh"}


def test_model_params_from_options_override_environment(tmp_path: Path) -> None:
    settings = load_settings(
        environ={HOME_VARIABLE: str(tmp_path), "CURSOR_MODEL_PARAMS": "reasoning=low"},
        overrides={"CURSOR_MODEL_PARAMS": ["reasoning=extra-high", "fast=false"]},
    )

    assert settings.cursor_model_params == {"reasoning": "extra-high", "fast": "false"}


def test_malformed_model_params_are_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match=r"CURSOR_MODEL_PARAMS: .*expected name=value, got 'xhigh'"):
        load_settings(environ={HOME_VARIABLE: str(tmp_path), "CURSOR_MODEL_PARAMS": "xhigh"})


def test_skills_without_directory_are_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="SKILLS requires SKILLS_DIR"):
        load_settings(environ={HOME_VARIABLE: str(tmp_path), "SKILLS": "pr-review"})


def test_overrides_win_over_environment_and_env_file(tmp_path: Path) -> None:
    write_env(tmp_path / ".env", "MAX_DIFF_CHARS=1000\nSKILLS_DIR=/from/file\n")

    settings = load_settings(
        environ={HOME_VARIABLE: str(tmp_path), "MAX_DIFF_CHARS": "2000"},
        overrides={
            "MAX_DIFF_CHARS": 300_000,
            "SKILLS_DIR": tmp_path,
            "SKILLS": ["pr-review"],
            "MAX_CONTEXT_CHARS": None,
        },
    )

    assert settings.max_diff_chars == 300_000
    assert settings.max_context_chars == 180_000
    assert settings.skills_dir == tmp_path.resolve()
    assert settings.skills == ("pr-review",)


def test_invalid_override_is_a_configuration_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="MAX_DIFF_CHARS"):
        load_settings(environ={HOME_VARIABLE: str(tmp_path)}, overrides={"MAX_DIFF_CHARS": 0})


def test_unknown_override_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Unknown settings: MAX_DIF_CHARS"):
        load_settings(environ={HOME_VARIABLE: str(tmp_path)}, overrides={"MAX_DIF_CHARS": 1})


def test_paths_are_resolved(tmp_path: Path) -> None:
    reports = tmp_path / "custom-reports"

    settings = load_settings(
        environ={
            HOME_VARIABLE: str(tmp_path / "home"),
            "REPOSITORY_PATH": str(tmp_path / "nested" / ".."),
            "REPORTS_DIR": str(reports),
        }
    )

    assert settings.repository_path == tmp_path.resolve()
    assert settings.reports_dir == reports


def test_openai_provider_reads_its_models_and_parameters(tmp_path: Path) -> None:
    settings = load_settings(
        environ={
            HOME_VARIABLE: str(tmp_path),
            "LLM_PROVIDER": "openai",
            "OPENAI_BASE_URL": "https://foundation-models.api.cloud.ru/v1",
            "OPENAI_MODEL": "deepseek-ai/DeepSeek-V4-Pro",
            "OPENAI_FALLBACK_MODELS": " moonshotai/kimi-k3, ,",
            "OPENAI_MODEL_PARAMS": "reasoning_effort=high",
        }
    )

    assert settings.llm_provider is LlmProvider.OPENAI
    assert settings.openai_fallback_models == ("moonshotai/kimi-k3",)
    assert settings.openai_model_params == {"reasoning_effort": "high"}


def test_unknown_provider_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="LLM_PROVIDER"):
        load_settings(environ={HOME_VARIABLE: str(tmp_path), "LLM_PROVIDER": "ollama"})
