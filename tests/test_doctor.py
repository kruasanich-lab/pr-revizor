from pathlib import Path
from typing import Any

import pytest

from ru.kruasanich.pr_reviewer import doctor as doctor_module
from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.cursor_api import ModelInfo
from ru.kruasanich.pr_reviewer.doctor import CheckResult, Doctor, Status
from ru.kruasanich.pr_reviewer.llm.json_http import HttpCallError
from ru.kruasanich.pr_reviewer.process import CommandResult

API_KEY = "crsr_secret_value"
MODEL = "composer-2.5"
MODELS = [
    ModelInfo("composer-2.5", {"fast": ("false", "true")}, [{"fast": "true"}, {"fast": "false"}]),
    ModelInfo(
        "gpt-5.3-codex",
        {"reasoning": ("low", "high", "extra-high"), "fast": ("false", "true")},
        [
            {"reasoning": reasoning, "fast": fast}
            for reasoning in ("low", "high", "extra-high")
            for fast in ("false", "true")
        ],
    ),
    ModelInfo(
        "claude-opus-5",
        {"thinking": ("false", "true"), "effort": ("high", "xhigh")},
        [
            {"thinking": "false", "effort": "high"},
            {"thinking": "true", "effort": "high"},
            {"thinking": "true", "effort": "xhigh"},
        ],
    ),
]


class FakeRunner:
    def __init__(self, responses: dict[tuple[str, ...], CommandResult]) -> None:
        self.responses = responses
        self.environments: dict[tuple[str, ...], dict[str, str] | None] = {}

    def __call__(
        self,
        args: list[str],
        *,
        timeout: float,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        command = tuple(args)
        self.environments[command] = env
        return self.responses.get(command, CommandResult(command, 1, stderr="failed"))


def succeeded(*args: str, stdout: str = "") -> tuple[tuple[str, ...], CommandResult]:
    return args, CommandResult(args, 0, stdout=stdout)


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    root = tmp_path / "repository"
    root.mkdir()
    wrapper = root / "gradlew"
    wrapper.write_text("#!/bin/sh\n")
    wrapper.chmod(0o755)
    return root


def healthy_responses(root: Path) -> dict[tuple[str, ...], CommandResult]:
    return dict(
        [
            succeeded("git", "--version", stdout="git version 2.39.5\n"),
            succeeded("gh", "--version", stdout="gh version 2.93.0 (2026-05-27)\nhttps://github.com/cli/cli\n"),
            succeeded("gh", "auth", "status", "--hostname", "github.com"),
            succeeded("git", "-C", str(root), "rev-parse", "--show-toplevel", stdout=f"{root}\n"),
            succeeded(
                "git", "-C", str(root), "remote", "get-url", "origin", stdout="git@github.com:ventrago/dap-pay.git\n"
            ),
        ]
    )


def make_doctor(root: Path, runner: FakeRunner | None = None, models: Any = None, **settings: Any) -> Doctor:
    skills_dir = root.parent / "default-skills"
    (skills_dir / "pr-review").mkdir(parents=True, exist_ok=True)
    (skills_dir / "pr-review" / "SKILL.md").write_text("# Review\n", encoding="utf-8")
    values: dict[str, Any] = {
        "home": root.parent / "home",
        "env_file": root.parent / "home" / ".env",
        "CURSOR_API_KEY": API_KEY,
        "CURSOR_MODEL": MODEL,
        "REPOSITORY_PATH": root,
        "SKILLS_DIR": skills_dir,
    }
    values.update(settings)
    return Doctor(
        settings=Settings(**values),
        run=runner or FakeRunner(healthy_responses(root)),
        list_models=models or (lambda *_: MODELS),
        python_version=(3, 12),
    )


def by_name(results: list[CheckResult]) -> dict[str, CheckResult]:
    return {result.name: result for result in results}


def test_healthy_environment_passes_every_check(repository: Path) -> None:
    results = make_doctor(repository).run_checks()

    assert [result.status for result in results] == [Status.OK] * len(results)
    assert by_name(results)["repository"].detail == f"ventrago/dap-pay ({repository})"
    assert by_name(results)["gh"].detail == "gh version 2.93.0 (2026-05-27)"


def test_old_python_fails(repository: Path) -> None:
    doctor = make_doctor(repository)
    old = Doctor(doctor.settings, doctor.run, doctor.list_models, python_version=(3, 11))

    assert by_name(old.run_checks())["python"].status is Status.FAIL


def test_missing_gh_fails(repository: Path) -> None:
    responses = healthy_responses(repository)
    responses[("gh", "--version")] = CommandResult(("gh", "--version"), None, error="executable not found: gh")

    result = by_name(make_doctor(repository, FakeRunner(responses)).run_checks())["gh"]

    assert result.status is Status.FAIL
    assert result.detail == "executable not found: gh"


def test_unauthenticated_gh_fails(repository: Path) -> None:
    responses = healthy_responses(repository)
    del responses[("gh", "auth", "status", "--hostname", "github.com")]

    result = by_name(make_doctor(repository, FakeRunner(responses)).run_checks())["gh auth"]

    assert result.status is Status.FAIL
    assert "gh auth login" in result.detail


def test_github_token_is_passed_only_to_gh_auth(repository: Path) -> None:
    runner = FakeRunner(healthy_responses(repository))

    results = by_name(make_doctor(repository, runner, GITHUB_TOKEN="ghp_token").run_checks())

    assert results["gh auth"].detail == "authenticated on github.com via GITHUB_TOKEN"
    auth_environment = runner.environments[("gh", "auth", "status", "--hostname", "github.com")]
    assert auth_environment is not None
    assert auth_environment["GH_TOKEN"] == "ghp_token"
    assert all(env is None for command, env in runner.environments.items() if command[:2] != ("gh", "auth"))


def test_skills_are_listed_with_their_size(repository: Path) -> None:
    skills_dir = repository.parent / "skills"
    (skills_dir / "pr-review").mkdir(parents=True)
    (skills_dir / "pr-review" / "SKILL.md").write_text("---\nname: pr-review\n---\nbody\n", encoding="utf-8")

    result = by_name(make_doctor(repository, SKILLS_DIR=skills_dir).run_checks())["skills"]

    assert result.status is Status.OK
    assert result.detail == f"1 from {skills_dir}: pr-review (5 chars)"


def test_unset_skills_directory_warns(repository: Path) -> None:
    result = by_name(make_doctor(repository, SKILLS_DIR=None).run_checks())["skills"]

    assert result.status is Status.WARN


def test_unknown_skill_fails(repository: Path) -> None:
    skills_dir = repository.parent / "skills"
    skills_dir.mkdir()

    result = by_name(make_doctor(repository, SKILLS_DIR=skills_dir, SKILLS="pr-review").run_checks())["skills"]

    assert result.status is Status.FAIL
    assert "pr-review" in result.detail


def test_missing_env_file_warns(repository: Path) -> None:
    result = by_name(make_doctor(repository, env_file=None).run_checks())[".env"]

    assert result.status is Status.WARN


def test_missing_api_key_fails_without_calling_cursor(repository: Path) -> None:
    def unexpected(api_key: str, timeout: float) -> list[str]:
        raise AssertionError("Cursor must not be called without a key")

    results = by_name(make_doctor(repository, models=unexpected, CURSOR_API_KEY=None).run_checks())

    assert results["cursor api key"].status is Status.FAIL
    assert "cursor model" not in results


def test_cursor_error_is_reported_without_the_key(repository: Path) -> None:
    def rejecting(api_key: str, timeout: float) -> list[str]:
        raise RuntimeError(f"invalid api key {api_key}")

    result = by_name(make_doctor(repository, models=rejecting).run_checks())["cursor api key"]

    assert result.status is Status.FAIL
    assert API_KEY not in result.detail
    assert "invalid api key ***" in result.detail


def test_unset_model_lists_available_models(repository: Path) -> None:
    result = by_name(make_doctor(repository, CURSOR_MODEL=None).run_checks())["cursor model"]

    assert result.status is Status.FAIL
    assert "composer-2.5, gpt-5.3-codex, claude-opus-5" in result.detail


def test_model_with_parameters_passes(repository: Path) -> None:
    result = by_name(
        make_doctor(repository, CURSOR_MODEL="gpt-5.3-codex", CURSOR_MODEL_PARAMS="reasoning=extra-high").run_checks()
    )["cursor model"]

    assert result.status is Status.OK
    assert result.detail == "gpt-5.3-codex (reasoning=extra-high)"


def test_model_without_parameters_lists_them(repository: Path) -> None:
    result = by_name(make_doctor(repository, CURSOR_MODEL="gpt-5.3-codex").run_checks())["cursor model"]

    assert result.status is Status.OK
    assert "default variant; parameters: reasoning=low|high|extra-high, fast=false|true" in result.detail


def test_effort_suffix_in_model_id_points_to_parameters(repository: Path) -> None:
    result = by_name(make_doctor(repository, CURSOR_MODEL="gpt-5.3-codex-xhigh").run_checks())["cursor model"]

    assert result.status is Status.FAIL
    assert "go to CURSOR_MODEL_PARAMS: gpt-5.3-codex has reasoning=low|high|extra-high" in result.detail


@pytest.mark.parametrize(
    ("model", "params", "message"),
    [
        ("gpt-5.3-codex", "effort=high", "'gpt-5.3-codex' has no parameter 'effort'"),
        (
            "gpt-5.3-codex",
            "reasoning=xhigh",
            "'reasoning' of 'gpt-5.3-codex' must be one of low|high|extra-high, got 'xhigh'",
        ),
        (
            "claude-opus-5",
            "thinking=false,effort=xhigh",
            "'claude-opus-5' has no variant with thinking=false,effort=xhigh",
        ),
    ],
)
def test_invalid_model_parameters_fail(repository: Path, model: str, params: str, message: str) -> None:
    result = by_name(make_doctor(repository, CURSOR_MODEL=model, CURSOR_MODEL_PARAMS=params).run_checks())[
        "cursor model"
    ]

    assert result.status is Status.FAIL
    assert message in result.detail


def test_unavailable_model_fails(repository: Path) -> None:
    result = by_name(make_doctor(repository, CURSOR_MODEL="unknown-model").run_checks())["cursor model"]

    assert result.status is Status.FAIL
    assert "'unknown-model' is not available" in result.detail


def test_directory_outside_git_warns_and_skips_gradle(tmp_path: Path) -> None:
    directory = tmp_path / "plain"
    directory.mkdir()
    responses = healthy_responses(directory)
    del responses[("git", "-C", str(directory), "rev-parse", "--show-toplevel")]

    results = by_name(make_doctor(directory, FakeRunner(responses)).run_checks())

    assert results["repository"].status is Status.WARN
    assert results["gradle wrapper"].status is Status.WARN
    assert "skipped" in results["gradle wrapper"].detail


def test_non_github_remote_warns(repository: Path) -> None:
    responses = healthy_responses(repository)
    responses.update(
        [succeeded("git", "-C", str(repository), "remote", "get-url", "origin", stdout="git@gitlab.com:a/b.git")]
    )

    result = by_name(make_doctor(repository, FakeRunner(responses)).run_checks())["repository"]

    assert result.status is Status.WARN


def test_missing_gradle_wrapper_warns(repository: Path) -> None:
    (repository / "gradlew").unlink()

    result = by_name(make_doctor(repository).run_checks())["gradle wrapper"]

    assert result.status is Status.WARN
    assert "not found" in result.detail


def test_non_executable_gradle_wrapper_warns(repository: Path) -> None:
    (repository / "gradlew").chmod(0o644)

    result = by_name(make_doctor(repository).run_checks())["gradle wrapper"]

    assert result.status is Status.WARN
    assert "not executable" in result.detail


def test_checks_environment_is_verified_only_for_local_checks(
    repository: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(doctor_module, "installed_jdks", lambda: [Path("/usr/lib/jvm/temurin-21")])
    monkeypatch.setattr(doctor_module, "DOCKER_SOCKET", repository / "missing.sock")

    without_checks = by_name(make_doctor(repository).run_checks())
    with_checks = by_name(make_doctor(repository, RUN_LOCAL_CHECKS=True).run_checks())

    assert "jdk" not in without_checks
    assert with_checks["jdk"].detail == "temurin-21"
    assert with_checks["docker for tests"].status is Status.WARN


def test_missing_jdks_fail_when_checks_are_enabled(repository: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor_module, "installed_jdks", list)

    result = by_name(make_doctor(repository, RUN_LOCAL_CHECKS=True).run_checks())["jdk"]

    assert result.status is Status.FAIL
    assert "pr-reviewer:checks" in result.detail


def openai_doctor(root: Path, models: Any, **settings: Any) -> Doctor:
    doctor = make_doctor(
        root,
        LLM_PROVIDER="openai",
        OPENAI_BASE_URL="https://models.example/v1",
        OPENAI_API_KEY="openai-secret",
        OPENAI_MODEL="deepseek-ai/DeepSeek-V4-Pro",
        OPENAI_FALLBACK_MODELS="moonshotai/kimi-k3",
        **settings,
    )
    return Doctor(doctor.settings, doctor.run, list_openai=models, python_version=(3, 12))


def test_openai_provider_checks_the_main_and_the_fallback_models(repository: Path) -> None:
    doctor = openai_doctor(repository, lambda *_: ["deepseek-ai/DeepSeek-V4-Pro", "moonshotai/kimi-k3"])

    checks = by_name(doctor.run_checks())

    assert "cursor api key" not in checks
    assert checks["openai api key"].status is Status.OK
    assert checks["openai model"].detail == (
        "deepseek-ai/DeepSeek-V4-Pro; fallback: moonshotai/kimi-k3; parameters: none"
    )


def test_openai_fallback_missing_from_the_list_fails(repository: Path) -> None:
    doctor = openai_doctor(repository, lambda *_: ["deepseek-ai/DeepSeek-V4-Pro"])

    check = by_name(doctor.run_checks())["openai model"]

    assert (check.status, check.detail) == (Status.FAIL, "not in the model list: moonshotai/kimi-k3")


def test_unreachable_openai_provider_fails_with_the_reason(repository: Path) -> None:
    def refused(*_: Any) -> list[str]:
        raise HttpCallError(401, "HTTP 401: bad key")

    check = by_name(openai_doctor(repository, refused).run_checks())["openai api key"]

    assert (check.status, check.detail) == (Status.FAIL, "https://models.example/v1: HTTP 401: bad key")
