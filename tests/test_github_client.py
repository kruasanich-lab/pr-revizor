import json
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.github_client import (
    AuthenticationError,
    DiffTooLargeError,
    GitHubClient,
    GitHubError,
    NetworkError,
    PullRequestNotFoundError,
    RateLimitError,
    RepositoryNotAccessibleError,
    classify_failure,
)
from ru.kruasanich.pr_reviewer.models import PullRequestInfo
from ru.kruasanich.pr_reviewer.process import CommandResult
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget

TARGET = PullRequestTarget("ventrago/dap-pay", 592)
BASE_SHA = "37f23a929b4f514200d5d48a69c75041ca82490d"
HEAD_SHA = "632d1d757aeb6811ef43238ef47a5fbfb2d38149"

# Shape of a real `gh pr view --json` response.
VIEW = {
    "additions": 1262,
    "author": {"id": "MDQ6VXNlcjYxMDUyNDM=", "is_bot": False, "login": "Kruasanich", "name": "Author"},
    "baseRefName": "develop",
    "baseRefOid": BASE_SHA,
    "body": "",
    "changedFiles": 32,
    "headRefName": "dap-69686686-v2",
    "headRefOid": HEAD_SHA,
    "headRepository": {"id": "R_kgDOIGCVhw", "name": "dap-pay", "nameWithOwner": "ventrago/dap-pay"},
    "isCrossRepository": False,
    "isDraft": False,
    "number": 592,
    "state": "OPEN",
    "title": "Tax holds",
    "url": "https://github.com/ventrago/dap-pay/pull/592",
}


class RecordingRunner:
    def __init__(self, result: CommandResult) -> None:
        self.result = result
        self.calls: list[tuple[tuple[str, ...], dict[str, str] | None]] = []

    def __call__(
        self, args: list[str], *, timeout: float, env: dict[str, str] | None = None, **_: object
    ) -> CommandResult:
        self.calls.append((tuple(args), env))
        return self.result


def client(tmp_path: Path, result: CommandResult) -> tuple[GitHubClient, RecordingRunner]:
    runner = RecordingRunner(result)
    return GitHubClient(Settings(home=tmp_path, GITHUB_TOKEN="ghp_token"), runner), runner


def failure(stderr: str, returncode: int = 1, command: tuple[str, ...] = ("gh", "pr", "view")) -> CommandResult:
    return CommandResult(command, returncode, stderr=stderr)


def test_pull_request_is_mapped_from_gh_view(tmp_path: Path) -> None:
    github, runner = client(tmp_path, CommandResult(("gh",), 0, stdout=json.dumps(VIEW)))

    info = github.pull_request(TARGET)

    assert info == PullRequestInfo(
        number=592,
        title="Tax holds",
        body=None,
        url="https://github.com/ventrago/dap-pay/pull/592",
        repository="ventrago/dap-pay",
        author="Kruasanich",
        base_branch="develop",
        head_branch="dap-69686686-v2",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        head_repository="ventrago/dap-pay",
        is_cross_repository=False,
        state="OPEN",
        is_draft=False,
        changed_file_count=32,
    )
    ((args, env),) = runner.calls
    assert args[:4] == ("gh", "pr", "view", "592")
    assert args[-2:] == ("--repo", "github.com/ventrago/dap-pay")
    assert env is not None
    assert env["GH_TOKEN"] == "ghp_token"


def test_deleted_author_and_fork_repository(tmp_path: Path) -> None:
    view = VIEW | {"author": None, "headRepository": None, "isCrossRepository": True}
    github, _ = client(tmp_path, CommandResult(("gh",), 0, stdout=json.dumps(view)))

    info = github.pull_request(TARGET)

    assert (info.author, info.head_repository, info.is_cross_repository) == ("ghost", None, True)


@pytest.mark.parametrize(
    "stdout",
    ["not json", json.dumps(VIEW | {"headRefOid": "HEAD"}), json.dumps(VIEW | {"number": 1})],
)
def test_unexpected_view_response_is_an_error(tmp_path: Path, stdout: str) -> None:
    github, _ = client(tmp_path, CommandResult(("gh",), 0, stdout=stdout))

    with pytest.raises(GitHubError):
        github.pull_request(TARGET)


def test_diff_is_requested_without_color(tmp_path: Path) -> None:
    github, runner = client(tmp_path, CommandResult(("gh",), 0, stdout="diff --git a/x b/x\n"))

    assert github.diff(TARGET) == "diff --git a/x b/x\n"
    ((args, _),) = runner.calls
    assert args == ("gh", "pr", "diff", "592", "--color", "never", "--repo", "github.com/ventrago/dap-pay")


def test_failures_raise_typed_errors(tmp_path: Path) -> None:
    github, _ = client(tmp_path, failure("GraphQL: Could not resolve to a PullRequest with the number of 592."))

    with pytest.raises(PullRequestNotFoundError, match="ventrago/dap-pay#592 does not exist"):
        github.diff(TARGET)


# Messages captured from gh 2.100 and git 2.39.
@pytest.mark.parametrize(
    ("result", "error_type"),
    [
        (
            failure("GraphQL: Could not resolve to a PullRequest with the number of 999999. (repository.pullRequest)"),
            PullRequestNotFoundError,
        ),
        (
            failure("GraphQL: Could not resolve to a Repository with the name 'ventrago/nope'. (repository)"),
            RepositoryNotAccessibleError,
        ),
        (
            failure(
                "HTTP 401: Bad credentials (https://api.github.com/graphql)\nTry authenticating with:  gh auth login -h github.com"
            ),
            AuthenticationError,
        ),
        (failure("To get started with GitHub CLI, please run:  gh auth login", returncode=4), AuthenticationError),
        (
            failure("error connecting to api.github.com\ncheck your internet connection or https://githubstatus.com"),
            NetworkError,
        ),
        (failure("HTTP 403: API rate limit exceeded for user ID 1."), RateLimitError),
        (failure("GraphQL: You have exceeded a secondary rate limit."), RateLimitError),
        (
            failure(
                "could not find pull request diff: HTTP 406: Sorry, the diff exceeded the maximum number of files (300). "
                "(https://api.github.com/repos/o/r/pulls/1)\nPullRequest.diff too_large"
            ),
            DiffTooLargeError,
        ),
        (
            failure(
                "remote: Repository not found.\nfatal: repository 'https://github.com/o/r.git/' not found",
                128,
                ("git",),
            ),
            RepositoryNotAccessibleError,
        ),
        (
            failure(
                "fatal: could not read Username for 'https://github.com': terminal prompts disabled", 128, ("git",)
            ),
            AuthenticationError,
        ),
        (
            failure(
                "fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com",
                128,
                ("git",),
            ),
            NetworkError,
        ),
        (CommandResult(("gh",), None, error="timed out after 60s", timed_out=True), NetworkError),
    ],
)
def test_failure_classification(result: CommandResult, error_type: type[GitHubError]) -> None:
    assert type(classify_failure(result, TARGET)) is error_type


def test_unknown_failure_keeps_first_error_line() -> None:
    error = classify_failure(failure("\nsomething unusual happened\nmore"), TARGET)

    assert type(error) is GitHubError
    assert "something unusual happened" in str(error)


def test_rate_limits_are_retried(tmp_path: Path) -> None:
    runner = RecordingRunner(failure("HTTP 403: API rate limit exceeded for user ID 1."))
    settings = Settings(home=tmp_path, RETRY_ATTEMPTS=3, RETRY_DELAY_SECONDS=0)

    with pytest.raises(RateLimitError):
        GitHubClient(settings, runner).diff(TARGET)

    assert len(runner.calls) == 3


def test_a_missing_pull_request_is_not_retried(tmp_path: Path) -> None:
    runner = RecordingRunner(failure("GraphQL: Could not resolve to a PullRequest with the number of 592."))
    settings = Settings(home=tmp_path, RETRY_ATTEMPTS=3, RETRY_DELAY_SECONDS=0)

    with pytest.raises(PullRequestNotFoundError):
        GitHubClient(settings, runner).diff(TARGET)

    assert len(runner.calls) == 1
