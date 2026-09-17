"""Interpretation of Gradle output: the outcome of a task run and the part of the log worth showing."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from itertools import takewhile

from .process import CommandResult

EXCERPT_CHARS = 8_000
_TAIL_LINES = 40

_MISSING_TASK = re.compile(r"Task '[^']+' not found in (?:root )?project|Cannot locate tasks that match")
_DIAGNOSTIC = re.compile(
    r"^(e: |error: )|\.(kt|kts|java):\d+(:\d+)?[: ]|^\S.* FAILED$|tests completed, \d+ failed|weighted issues"
)
_ENVIRONMENT_CAUSES = {
    "dependency resolution": (
        "Could not resolve ",
        "Could not GET",
        "Could not HEAD",
        "Could not download",
        "No cached version of",
        "available for offline mode",
        "Could not install Gradle distribution",
    ),
    "network": (
        "UnknownHostException",
        "Connect timed out",
        "Connection refused",
        "Read timed out",
        "No route to host",
    ),
    "JDK": (
        "No matching toolchains found",
        "Cannot find a Java installation",
        "No locally installed toolchains match",
        "Unsupported class file major version",
        "Gradle requires JVM",
        "Unsupported Java",
    ),
    "Docker for Testcontainers": (
        "Could not find a valid Docker environment",
        "DockerClientProviderStrategy",
        "Previous attempts to find a Docker environment failed",
    ),
    "memory": (
        "OutOfMemoryError",
        "Java heap space",
        "Daemon disappeared",
        "daemon disappeared",
        "unable to create native thread",
    ),
}


class CheckStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ENVIRONMENT_FAILURE = "environment_failure"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class Outcome:
    status: CheckStatus
    reason: str


def classify(result: CommandResult) -> Outcome:
    """Separate code failures from missing tasks and failures of the environment the build ran in."""
    if result.returncode is None:
        return Outcome(CheckStatus.ENVIRONMENT_FAILURE, result.error or "Gradle could not be started")
    if result.ok:
        return Outcome(CheckStatus.PASSED, "exit code 0")
    output = f"{result.stdout}\n{result.stderr}"
    if _MISSING_TASK.search(output):
        return Outcome(CheckStatus.SKIPPED, "the task does not exist in this project")
    cause = next((cause for cause, markers in _ENVIRONMENT_CAUSES.items() if any(m in output for m in markers)), None)
    if cause is not None:
        return Outcome(CheckStatus.ENVIRONMENT_FAILURE, cause)
    return Outcome(CheckStatus.FAILED, f"exit code {result.returncode}")


def log_text(result: CommandResult) -> str:
    parts = [result.stdout, result.stderr, f"[pr-reviewer] {result.error}" if result.error else ""]
    return "\n".join(part.rstrip("\n") for part in parts if part) + "\n"


def failure_excerpt(log: str, limit: int = EXCERPT_CHARS) -> str:
    """Compiler errors, failed tests, lint issues and Gradle's "What went wrong" sections; the log tail otherwise."""
    lines = log.splitlines()
    indexes = sorted({*_diagnostic_lines(lines), *_failure_sections(lines)})
    text = ("\n".join(lines[index] for index in indexes) or "\n".join(lines[-_TAIL_LINES:])).rstrip()
    return text if len(text) <= limit else f"{text[:limit]}\n... (truncated)"


def _diagnostic_lines(lines: Sequence[str]) -> Iterator[int]:
    for index, line in enumerate(lines):
        if not _DIAGNOSTIC.search(line):
            continue
        yield index
        if line.endswith(" FAILED"):
            # The indented exception lines that follow a failed test.
            followers = range(index + 1, min(index + 3, len(lines)))
            yield from takewhile(lambda follower: lines[follower].startswith((" ", "\t")), followers)


def _failure_sections(lines: Sequence[str]) -> Iterator[int]:
    inside = False
    for index, line in enumerate(lines):
        if line.startswith("* What went wrong:"):
            inside = True
        elif line.startswith("* Try:"):
            inside = False
        if inside:
            yield index
