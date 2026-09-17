"""Local Gradle checks at the head commit of a pull request.

The checks run in a temporary worktree of the cache clone, so the reviewed checkout is never
touched. Build scripts of the pull request are executed: callers confirm this for pull requests
from forks. Gradle gets a minimal environment without the tool's secrets.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import gradle_output
from .config import Settings
from .git_cache import GitCache
from .gradle_output import CheckStatus
from .process import CommandResult, CommandRunner, run_command
from .targets import PullRequestTarget

JDK_DIRECTORY = Path("/usr/lib/jvm")
DOCKER_SOCKET = Path("/var/run/docker.sock")

_LOG_FILES = {"check": "gradle-check.txt", "detekt": "detekt.txt", "ktlintCheck": "ktlint.txt"}
_GRADLE_ENVIRONMENT = (
    "PATH", "HOME", "LANG", "LC_ALL", "TZ", "JAVA_HOME", "GRADLE_USER_HOME", "GRADLE_RO_DEP_CACHE",
    "DOCKER_HOST", "TESTCONTAINERS_HOST_OVERRIDE", "TESTCONTAINERS_RYUK_DISABLED",
)  # fmt: skip


@dataclass(frozen=True)
class GradleTaskResult:
    task: str
    status: CheckStatus
    reason: str
    log_file: str
    excerpt: str = ""


@dataclass(frozen=True)
class ChecksReport:
    results: tuple[GradleTaskResult, ...]
    logs: Mapping[str, str]
    """Log file name to the full Gradle output."""

    @property
    def environment_failures(self) -> tuple[GradleTaskResult, ...]:
        return tuple(result for result in self.results if result.status is CheckStatus.ENVIRONMENT_FAILURE)


@dataclass(frozen=True)
class GradleChecks:
    settings: Settings
    cache: GitCache
    run: CommandRunner = run_command

    def run_checks(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> ChecksReport:
        with self.cache.worktree(target, base_sha, head_sha) as worktree:
            if not (worktree / "gradlew").is_file():
                return self._all_skipped("the repository has no Gradle wrapper")
            try:
                runs = [self._run_task(worktree, task) for task in self.settings.check_tasks]
            finally:
                self._gradle(worktree, ["--stop"], self.settings.command_timeout_seconds)
        return ChecksReport(tuple(result for result, _ in runs), {result.log_file: log for result, log in runs})

    def _run_task(self, worktree: Path, task: str) -> tuple[GradleTaskResult, str]:
        output = self._gradle(worktree, [task, "--continue"], self.settings.check_timeout_seconds)
        log = gradle_output.log_text(output)
        outcome = gradle_output.classify(output)
        excerpt = gradle_output.failure_excerpt(log) if outcome.status is CheckStatus.FAILED else ""
        return GradleTaskResult(task, outcome.status, outcome.reason, log_file_name(task), excerpt), log

    def _all_skipped(self, reason: str) -> ChecksReport:
        results = tuple(
            GradleTaskResult(task, CheckStatus.SKIPPED, reason, log_file_name(task))
            for task in self.settings.check_tasks
        )
        return ChecksReport(results, {})

    def _gradle(self, worktree: Path, arguments: Sequence[str], timeout: float) -> CommandResult:
        offline = ["--offline"] if self.settings.gradle_offline else []
        command = ["sh", "./gradlew", *arguments, "--console=plain", *offline, *java_properties()]
        return self.run(command, timeout=timeout, cwd=worktree, env=gradle_environment())


def log_file_name(task: str) -> str:
    return _LOG_FILES.get(task, f"gradle-{re.sub(r'[^A-Za-z0-9_.-]', '-', task)}.txt")


def gradle_environment() -> dict[str, str]:
    """Only what Gradle needs: build scripts of the pull request must not see the tool's variables."""
    return {name: os.environ[name] for name in _GRADLE_ENVIRONMENT if name in os.environ} | {"CI": "true"}


def java_properties() -> list[str]:
    properties = [
        "-Porg.gradle.java.installations.auto-download=false",
        # In-process Kotlin compilation avoids a second daemon in the memory-limited container.
        "-Pkotlin.compiler.execution.strategy=in-process",
    ]
    if installations := installed_jdks():
        properties.append(f"-Porg.gradle.java.installations.paths={','.join(map(str, installations))}")
    return properties


def installed_jdks() -> list[Path]:
    return sorted(path for path in JDK_DIRECTORY.glob("temurin-*") if path.is_dir())
