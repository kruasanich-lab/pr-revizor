"""The review as one GitHub comment, created once per pull request and updated by later reviews.

Nothing is published without an explicit flag and a confirmation. The review event is chosen by
the caller and defaults to a comment; the tool never merges.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .github_client import REJECTED_ERRORS, TRANSIENT_ERRORS, GitHubError, classify_failure
from .github_env import github_environment
from .models import ReviewEvent
from .process import CommandRunner, run_command
from .retry import with_retries
from .targets import PullRequestTarget

COMMENT_LIMIT = 65_000
"""GitHub rejects longer comments."""


def marker(target: PullRequestTarget) -> str:
    """Identifies the comment of this tool for this pull request."""
    return f"<!-- pr-reviewer: {target.owner}/{target.name}#{target.number} -->"


def revision_marker(head_sha: str) -> str:
    return f"<!-- pr-reviewer-revision: {head_sha} -->"


def inline_marker(target: PullRequestTarget, head_sha: str, path: str, line: int) -> str:
    """Identifies one inline comment: repeating a review must not repeat the comments."""
    return f"<!-- pr-reviewer: {target.owner}/{target.name}#{target.number} {head_sha[:12]} {path}:{line} -->"


@dataclass(frozen=True)
class InlineComment:
    path: str
    line: int
    body: str
    start_line: int | None = None

    def payload(self) -> dict[str, object]:
        """The shape of a review comment in the GitHub API; ``RIGHT`` is the new file."""
        anchor = {"start_line": self.start_line, "start_side": "RIGHT"} if self.start_line is not None else {}
        return {"path": self.path, "line": self.line, "side": "RIGHT", "body": self.body} | anchor


@dataclass(frozen=True)
class PublishedReview:
    url: str
    comments: int
    event: ReviewEvent = ReviewEvent.COMMENT


@dataclass(frozen=True)
class PublishedComment:
    url: str
    updated: bool
    """``True`` when an earlier comment of this tool was updated instead of creating a new one."""


@dataclass(frozen=True)
class CommentPublisher:
    settings: Settings
    run: CommandRunner = run_command

    def publish(self, target: PullRequestTarget, body: str) -> PublishedComment:
        existing = self.existing_comment(target)
        if existing is None:
            created = self._api(
                ["--method", "POST", f"{self._issue(target)}/comments"], target, {"body": body}, REJECTED_ERRORS
            )
            return PublishedComment(_html_url(created), updated=False)
        updated = self._api(
            ["--method", "PATCH", f"{self._repository(target)}/issues/comments/{existing}"], target, {"body": body}
        )
        return PublishedComment(_html_url(updated), updated=True)

    def publish_review(
        self,
        target: PullRequestTarget,
        head_sha: str,
        body: str,
        comments: Sequence[InlineComment],
        event: ReviewEvent = ReviewEvent.COMMENT,
    ) -> PublishedReview:
        """One review with comments on lines, submitted with ``event``."""
        payload = {
            "commit_id": head_sha,
            "event": event.api_value,
            "body": body,
            "comments": [comment.payload() for comment in comments],
        }
        response = self._api(["--method", "POST", f"{self._pull(target)}/reviews"], target, payload, REJECTED_ERRORS)
        return PublishedReview(_html_url(response), len(comments), event)

    def published_inline_markers(self, target: PullRequestTarget) -> set[str]:
        """Markers of the inline comments this tool has already left on the pull request."""
        listing = self._api(
            [f"{self._pull(target)}/comments", "--paginate", "--jq", ".[] | {id, login: .user.login, body}"], target
        )
        return {
            line
            for comment in _comments(listing)
            for line in str(comment["body"]).splitlines()
            if line.startswith("<!-- pr-reviewer: ")
        }

    def existing_comment(self, target: PullRequestTarget) -> int | None:
        """The id of the last comment of this tool written by the authenticated user."""
        login = self._api(["user", "--jq", ".login"], target).strip()
        listing = self._api(
            [f"{self._issue(target)}/comments", "--paginate", "--jq", ".[] | {id, login: .user.login, body}"],
            target,
        )
        own = [
            comment["id"]
            for comment in _comments(listing)
            if comment["login"] == login and marker(target) in comment["body"]
        ]
        return int(own[-1]) if own else None

    def _api(
        self,
        arguments: list[str],
        target: PullRequestTarget,
        body: Mapping[str, object] | None = None,
        retry_on: tuple[type[GitHubError], ...] = TRANSIENT_ERRORS,
    ) -> str:
        payload = json.dumps(body) if body is not None else None
        stdin_option = ["--input", "-"] if payload is not None else []

        def call() -> str:
            result = self.run(
                ["gh", "api", *arguments, *stdin_option],
                timeout=self.settings.command_timeout_seconds,
                env=github_environment(self.settings),
                input=payload,
            )
            if not result.ok:
                raise classify_failure(result, target)
            return result.stdout

        return with_retries(call, retry_on, self.settings.retry_attempts, self.settings.retry_delay_seconds)

    def _issue(self, target: PullRequestTarget) -> str:
        return f"{self._repository(target)}/issues/{target.number}"

    def _pull(self, target: PullRequestTarget) -> str:
        return f"{self._repository(target)}/pulls/{target.number}"

    def _repository(self, target: PullRequestTarget) -> str:
        return f"repos/{target.repository}"


def _comments(listing: str) -> list[dict[str, Any]]:
    """One JSON object per line, as produced by ``gh api --jq``."""
    try:
        return [json.loads(line) for line in listing.splitlines() if line.strip()]
    except json.JSONDecodeError:
        raise _unexpected_response() from None


def _html_url(response: str) -> str:
    try:
        return str(json.loads(response)["html_url"])
    except (json.JSONDecodeError, KeyError, TypeError):
        raise _unexpected_response() from None


def _unexpected_response() -> GitHubError:
    return GitHubError("Unexpected response from the GitHub comments API")
