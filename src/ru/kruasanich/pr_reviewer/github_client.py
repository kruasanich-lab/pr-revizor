"""Pull request data from GitHub through the GitHub CLI."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import Settings
from .errors import ReviewerError
from .github_env import github_environment
from .models import PullRequestInfo
from .process import CommandResult, CommandRunner, run_command
from .retry import with_retries
from .targets import PullRequestTarget

_PULL_REQUEST_FIELDS = ",".join(
    [
        "number",
        "title",
        "body",
        "url",
        "author",
        "baseRefName",
        "headRefName",
        "baseRefOid",
        "headRefOid",
        "headRepository",
        "isCrossRepository",
        "state",
        "isDraft",
        "changedFiles",
    ]
)
_NETWORK_MARKERS = (
    "error connecting to",
    "could not resolve host",
    "couldn't connect to server",
    "connection refused",
    "connection timed out",
    "i/o timeout",
    "no such host",
    "tls handshake",
)
_AUTHENTICATION_MARKERS = (
    "gh auth login",
    "http 401",
    "bad credentials",
    "authentication failed",
    "could not read username",
)


class GitHubError(ReviewerError):
    """A GitHub call failed. The message is safe to show to the user."""


class AuthenticationError(GitHubError):
    pass


class RepositoryNotAccessibleError(GitHubError):
    pass


class PullRequestNotFoundError(GitHubError):
    pass


class RateLimitError(GitHubError):
    pass


class NetworkError(GitHubError):
    pass


class DiffTooLargeError(GitHubError):
    pass


TRANSIENT_ERRORS = (RateLimitError, NetworkError)
"""Failures that usually pass on their own; safe to repeat for a call that only reads."""

REJECTED_ERRORS = (RateLimitError,)
"""Failures that mean GitHub refused the call before it took effect.

A call that creates something - a review, a comment, a reply in a thread - may only be repeated
after one of these. A network error or a timeout says nothing about whether GitHub applied the
request: the answer was lost, not the request, and repeating it posts the thing twice.
"""


@dataclass(frozen=True)
class _FailureRule:
    markers: tuple[str, ...]
    """Lower-case fragments of ``gh`` or ``git`` output."""
    error: Callable[[PullRequestTarget], GitHubError]


_AUTHENTICATION_MESSAGE = "GitHub authentication failed; set GITHUB_TOKEN or log in with `gh auth login`"
_GH_NOT_AUTHENTICATED_EXIT_CODE = 4

# Checked in order: an authentication failure also mentions the repository, for example.
_FAILURE_RULES = (
    _FailureRule(_AUTHENTICATION_MARKERS, lambda _: AuthenticationError(_AUTHENTICATION_MESSAGE)),
    _FailureRule(("rate limit",), lambda _: RateLimitError("GitHub API rate limit exceeded; retry later")),
    _FailureRule(
        ("too_large", "http 406"),
        lambda target: DiffTooLargeError(f"The diff of {target} is too large for the GitHub API"),
    ),
    _FailureRule(
        ("could not resolve to a pullrequest",),
        lambda target: PullRequestNotFoundError(f"Pull request {target} does not exist"),
    ),
    _FailureRule(
        ("could not resolve to a repository", "repository not found", "http 404"),
        lambda target: RepositoryNotAccessibleError(
            f"Repository {target.repository} does not exist or is not accessible with the current GitHub credentials"
        ),
    ),
    _FailureRule(_NETWORK_MARKERS, lambda _: NetworkError("Cannot reach GitHub; check the network connection")),
)


def classify_failure(result: CommandResult, target: PullRequestTarget) -> GitHubError:
    """Translate a failed ``gh`` or ``git`` call into a typed error with an actionable message."""
    if result.timed_out:
        return NetworkError(f"GitHub did not respond in time ({result.error})")
    if result.returncode is None:
        return GitHubError(result.error or "command could not be started")
    if result.args[:1] == ("gh",) and result.returncode == _GH_NOT_AUTHENTICATED_EXIT_CODE:
        return AuthenticationError(_AUTHENTICATION_MESSAGE)
    output = f"{result.stderr}\n{result.stdout}".lower()
    rule = next((rule for rule in _FAILURE_RULES if any(marker in output for marker in rule.markers)), None)
    if rule is None:
        return GitHubError(f"`{' '.join(result.args[:3])}` failed: {result.first_error_line}")
    return rule.error(target)


class _Login(BaseModel):
    login: str


class _Repository(BaseModel):
    name_with_owner: str = Field(alias="nameWithOwner")


class _PullRequestView(BaseModel):
    model_config = ConfigDict(extra="ignore")

    number: int
    title: str
    body: str | None = None
    url: str
    author: _Login | None = None
    base_ref_name: str = Field(alias="baseRefName")
    head_ref_name: str = Field(alias="headRefName")
    base_ref_oid: str = Field(alias="baseRefOid", pattern=r"^[0-9a-f]{40}$")
    head_ref_oid: str = Field(alias="headRefOid", pattern=r"^[0-9a-f]{40}$")
    head_repository: _Repository | None = Field(default=None, alias="headRepository")
    is_cross_repository: bool = Field(alias="isCrossRepository")
    state: str
    is_draft: bool = Field(alias="isDraft")
    changed_files: int = Field(alias="changedFiles")

    def to_info(self, repository: str) -> PullRequestInfo:
        return PullRequestInfo(
            number=self.number,
            title=self.title,
            body=self.body or None,
            url=self.url,
            repository=repository,
            # Deleted accounts come back without an author.
            author=self.author.login if self.author else "ghost",
            base_branch=self.base_ref_name,
            head_branch=self.head_ref_name,
            base_sha=self.base_ref_oid,
            head_sha=self.head_ref_oid,
            head_repository=self.head_repository.name_with_owner if self.head_repository else None,
            is_cross_repository=self.is_cross_repository,
            state=self.state,
            is_draft=self.is_draft,
            changed_file_count=self.changed_files,
        )


@dataclass(frozen=True)
class GitHubClient:
    settings: Settings
    run: CommandRunner = run_command

    def pull_request(self, target: PullRequestTarget) -> PullRequestInfo:
        output = self._gh(["pr", "view", str(target.number), "--json", _PULL_REQUEST_FIELDS], target)
        try:
            view = _PullRequestView.model_validate_json(output)
        except ValidationError:
            raise GitHubError(f"Unexpected response from `gh pr view` for {target}") from None
        if view.number != target.number:
            raise GitHubError(f"`gh pr view` returned pull request #{view.number} instead of {target}")
        return view.to_info(target.repository)

    def diff(self, target: PullRequestTarget) -> str:
        return self._gh(["pr", "diff", str(target.number), "--color", "never"], target)

    def _gh(self, args: list[str], target: PullRequestTarget) -> str:
        def call() -> str:
            result = self.run(
                ["gh", *args, "--repo", f"{self.settings.github_host}/{target.repository}"],
                timeout=self.settings.command_timeout_seconds,
                env=github_environment(self.settings),
            )
            if not result.ok:
                raise classify_failure(result, target)
            return result.stdout

        return with_retries(call, TRANSIENT_ERRORS, self.settings.retry_attempts, self.settings.retry_delay_seconds)
