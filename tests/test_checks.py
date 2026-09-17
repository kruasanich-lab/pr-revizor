import shutil
from pathlib import Path

import pytest
from git_repositories import CountingRunner, cache_for, commit, init_repository, publish

from ru.kruasanich.pr_reviewer.checks import GradleChecks, gradle_environment, log_file_name
from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.gradle_output import CheckStatus
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TARGET = PullRequestTarget("owner/service", 7)

# Stands in for the Gradle wrapper: each task prints what real Gradle prints for that situation.
FAKE_GRADLEW = """#!/bin/sh
env > "{environment_file}"
case "$1" in
  check) echo "BUILD SUCCESSFUL"; exit 0 ;;
  detekt) echo "Task 'detekt' not found in root project 'service'." >&2; exit 1 ;;
  compileKotlin)
    echo "e: file:///w/src/A.kt:3:5 Unresolved reference 'foo'."
    echo "* What went wrong:"
    echo "Execution failed for task ':compileKotlin'."
    echo "* Try:"
    exit 1 ;;
  dependencies) echo "Could not resolve all files for configuration ':runtimeClasspath'." >&2; exit 1 ;;
  --stop) exit 0 ;;
esac
"""


def remote_with(tmp_path: Path, files: dict[str, str | None]) -> tuple[Path, str, str]:
    work = init_repository(tmp_path / "work")
    base = commit(work, {"README.md": "service\n"}, "base")
    head = commit(work, files, "pull request")
    return publish(work, tmp_path / "remote.git", head), base, head


def gradle_checks(tmp_path: Path, remote: Path, tasks: str, runner: CountingRunner) -> GradleChecks:
    cache = cache_for(tmp_path, remote, runner)
    settings = cache.settings.model_copy(update={"check_tasks": tuple(tasks.split(","))})
    return GradleChecks(settings, cache, runner)


def test_each_task_is_run_classified_and_logged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CURSOR_API_KEY", "must-not-leak")
    environment_file = tmp_path / "gradle-environment.txt"
    remote, base, head = remote_with(tmp_path, {"gradlew": FAKE_GRADLEW.format(environment_file=environment_file)})
    runner = CountingRunner()

    report = gradle_checks(tmp_path, remote, "check,detekt,compileKotlin,dependencies", runner).run_checks(
        TARGET, base, head
    )

    assert [(result.task, result.status) for result in report.results] == [
        ("check", CheckStatus.PASSED),
        ("detekt", CheckStatus.SKIPPED),
        ("compileKotlin", CheckStatus.FAILED),
        ("dependencies", CheckStatus.ENVIRONMENT_FAILURE),
    ]
    compile_result = report.results[2]
    assert compile_result.excerpt.splitlines()[0] == "e: file:///w/src/A.kt:3:5 Unresolved reference 'foo'."
    assert set(report.logs) == {"gradle-check.txt", "detekt.txt", "gradle-compileKotlin.txt", "gradle-dependencies.txt"}
    assert "BUILD SUCCESSFUL" in report.logs["gradle-check.txt"]
    assert [result.task for result in report.environment_failures] == ["dependencies"]
    assert any(command[1:3] == ("./gradlew", "--stop") for command in runner.commands)
    assert "must-not-leak" not in environment_file.read_text(encoding="utf-8")


def test_repository_without_gradle_wrapper_skips_every_task(tmp_path: Path) -> None:
    remote, base, head = remote_with(tmp_path, {"src/A.kt": "class A\n"})

    report = gradle_checks(tmp_path, remote, "check,detekt", CountingRunner()).run_checks(TARGET, base, head)

    assert [(result.status, result.reason) for result in report.results] == [
        (CheckStatus.SKIPPED, "the repository has no Gradle wrapper"),
        (CheckStatus.SKIPPED, "the repository has no Gradle wrapper"),
    ]


def test_gradle_environment_passes_only_build_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JAVA_HOME", "/usr/lib/jvm/temurin-21")
    monkeypatch.setenv("GITHUB_TOKEN", "secret")

    environment = gradle_environment()

    assert environment["JAVA_HOME"] == "/usr/lib/jvm/temurin-21"
    assert environment["CI"] == "true"
    assert "GITHUB_TOKEN" not in environment


@pytest.mark.parametrize(
    ("task", "name"),
    [("check", "gradle-check.txt"), ("ktlintCheck", "ktlint.txt"), (":app:test", "gradle--app-test.txt")],
)
def test_log_file_names(task: str, name: str) -> None:
    assert log_file_name(task) == name


def test_task_names_that_look_like_options_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="invalid Gradle task names: --init-script"):
        Settings(home=tmp_path, CHECK_TASKS="check,--init-script")
