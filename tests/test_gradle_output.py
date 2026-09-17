import pytest

from ru.kruasanich.pr_reviewer.gradle_output import CheckStatus, classify, failure_excerpt, log_text
from ru.kruasanich.pr_reviewer.process import CommandResult


def gradle(returncode: int | None, stdout: str = "", stderr: str = "", error: str | None = None) -> CommandResult:
    return CommandResult(("sh", "./gradlew"), returncode, stdout, stderr, error, timed_out=error is not None)


@pytest.mark.parametrize(
    ("result", "status", "reason"),
    [
        (gradle(0, "BUILD SUCCESSFUL in 12s"), CheckStatus.PASSED, "exit code 0"),
        (
            gradle(1, stderr="Task 'detekt' not found in root project 'fns-service'."),
            CheckStatus.SKIPPED,
            "the task does not exist in this project",
        ),
        (
            gradle(1, stderr="Cannot locate tasks that match 'ktlintCheck' as task 'ktlintCheck' not found"),
            CheckStatus.SKIPPED,
            "the task does not exist in this project",
        ),
        (
            gradle(1, stderr="> Could not resolve all files for configuration ':compileClasspath'.\n> Could not GET"),
            CheckStatus.ENVIRONMENT_FAILURE,
            "dependency resolution",
        ),
        (
            gradle(1, stdout="java.lang.IllegalStateException at DockerClientProviderStrategy.java:232"),
            CheckStatus.ENVIRONMENT_FAILURE,
            "Docker for Testcontainers",
        ),
        (
            gradle(1, stderr="No matching toolchains found for requested specification: {languageVersion=25}"),
            CheckStatus.ENVIRONMENT_FAILURE,
            "JDK",
        ),
        (gradle(None, error="timed out after 1800s"), CheckStatus.ENVIRONMENT_FAILURE, "timed out after 1800s"),
        (gradle(1, stdout="e: file:///w/src/A.kt:3:5 Unresolved reference 'foo'."), CheckStatus.FAILED, "exit code 1"),
    ],
)
def test_outcome_separates_code_failures_from_environment(
    result: CommandResult, status: CheckStatus, reason: str
) -> None:
    outcome = classify(result)

    assert (outcome.status, outcome.reason) == (status, reason)


LOG = """> Task :compileKotlin
e: file:///w/src/main/kotlin/A.kt:3:5 Unresolved reference 'foo'.
> Task :compileKotlin FAILED
> Task :test
ReceiptServiceTest > saves receipt() FAILED
    org.opentest4j.AssertionFailedError at ReceiptServiceTest.kt:42
        Caused by: something
unrelated noise
3 tests completed, 1 failed

FAILURE: Build completed with 2 failures.

* What went wrong:
Execution failed for task ':compileKotlin'.
> Compilation error. See log for more details

* Try:
> Run with --stacktrace option to get the stack trace.
"""


def test_excerpt_keeps_compiler_errors_failed_tests_and_what_went_wrong() -> None:
    excerpt = failure_excerpt(LOG)

    assert excerpt.splitlines() == [
        "e: file:///w/src/main/kotlin/A.kt:3:5 Unresolved reference 'foo'.",
        "> Task :compileKotlin FAILED",
        "ReceiptServiceTest > saves receipt() FAILED",
        "    org.opentest4j.AssertionFailedError at ReceiptServiceTest.kt:42",
        "        Caused by: something",
        "3 tests completed, 1 failed",
        "* What went wrong:",
        "Execution failed for task ':compileKotlin'.",
        "> Compilation error. See log for more details",
    ]


def test_excerpt_falls_back_to_the_log_tail_and_is_limited() -> None:
    log = "\n".join(f"line {number}" for number in range(100))

    assert failure_excerpt(log).splitlines()[0] == "line 60"
    assert failure_excerpt(log, limit=20) == "line 60\nline 61\nline\n... (truncated)"


def test_log_text_joins_output_streams_and_the_error() -> None:
    result = CommandResult(("sh",), None, "out\n", "err\n", "timed out after 5s", timed_out=True)

    assert log_text(result) == "out\nerr\n[pr-reviewer] timed out after 5s\n"
