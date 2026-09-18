"""Review threads of a pull request: reading them, replying in one, and resolving it.

Only the GraphQL API exposes review threads, so these calls do not go through the REST helper.
A thread is replied to and resolved in that order, which makes a repeated run harmless: the
resolved thread is skipped the next time.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .config import Settings
from .github_client import REJECTED_ERRORS, TRANSIENT_ERRORS, GitHubError, classify_failure
from .github_env import github_environment
from .process import CommandRunner, run_command
from .retry import with_retries
from .targets import PullRequestTarget

_PAGE_SIZE = 100
_MAX_PAGES = 20
_COMMENTS_PER_THREAD = 20
"""Enough to see whether a conversation happened; a thread longer than this is one either way."""

_THREADS_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!, $cursor: String) {{
  viewer {{ login }}
  repository(owner: $owner, name: $name) {{
    pullRequest(number: $number) {{
      reviewThreads(first: {_PAGE_SIZE}, after: $cursor) {{
        nodes {{
          id isResolved isOutdated path line
          comments(first: {_COMMENTS_PER_THREAD}) {{ nodes {{ body author {{ login }} }} }}
        }}
        pageInfo {{ hasNextPage endCursor }}
      }}
    }}
  }}
}}
"""

_REPLY_MUTATION = """
mutation($thread: ID!, $body: String!) {
  addPullRequestReviewThreadReply(input: {pullRequestReviewThreadId: $thread, body: $body}) {
    comment { url }
  }
}
"""

_RESOLVE_MUTATION = """
mutation($thread: ID!) {
  resolveReviewThread(input: {threadId: $thread}) { thread { isResolved } }
}
"""


@dataclass(frozen=True)
class ThreadComment:
    author: str
    body: str


@dataclass(frozen=True)
class ReviewThread:
    id: str
    is_resolved: bool
    is_outdated: bool
    """The lines the thread hangs on are no longer part of the diff."""
    path: str | None
    line: int | None
    comments: tuple[ThreadComment, ...]
    answered_by_others: bool
    """Somebody other than this tool has written in the thread, so it is a conversation."""

    @property
    def first_comment(self) -> str:
        """The body of the comment that opened the thread; it carries the marker of this tool."""
        return self.comments[0].body if self.comments else ""

    def carries(self, marker: str) -> bool:
        return marker in self.first_comment


@dataclass(frozen=True)
class ThreadClient:
    settings: Settings
    run: CommandRunner = run_command

    def threads(self, target: PullRequestTarget) -> tuple[ReviewThread, ...]:
        collected: list[ReviewThread] = []
        cursor: str | None = None
        for _ in range(_MAX_PAGES):
            page, viewer = self._page(target, cursor)
            collected += [_thread(node, viewer) for node in page["nodes"]]
            if not page["pageInfo"]["hasNextPage"]:
                break
            cursor = str(page["pageInfo"]["endCursor"])
        return tuple(collected)

    def reply(self, target: PullRequestTarget, thread_id: str, body: str) -> None:
        """A reply cannot be repeated blindly: a lost answer would leave the thread with two."""
        self._graphql(_REPLY_MUTATION, target, {"thread": thread_id, "body": body}, REJECTED_ERRORS)

    def resolve(self, target: PullRequestTarget, thread_id: str) -> None:
        """Resolving an already resolved thread changes nothing, so a repeat is harmless."""
        self._graphql(_RESOLVE_MUTATION, target, {"thread": thread_id})

    def _page(self, target: PullRequestTarget, cursor: str | None) -> tuple[dict[str, Any], str]:
        """One page of threads, and the login this tool is authenticated as."""
        variables: dict[str, object] = {"owner": target.owner, "name": target.name, "number": target.number}
        if cursor is not None:
            variables["cursor"] = cursor
        response = self._graphql(_THREADS_QUERY, target, variables)
        try:
            data = json.loads(response)["data"]
            return dict(data["repository"]["pullRequest"]["reviewThreads"]), str(data["viewer"]["login"])
        except (json.JSONDecodeError, KeyError, TypeError):
            raise GitHubError(f"Unexpected response from the GitHub review threads API for {target}") from None

    def _graphql(
        self,
        query: str,
        target: PullRequestTarget,
        variables: Mapping[str, object],
        retry_on: tuple[type[GitHubError], ...] = TRANSIENT_ERRORS,
    ) -> str:
        arguments = ["api", "graphql", "-f", f"query={query}", *_variables(variables)]

        def call() -> str:
            result = self.run(
                ["gh", *arguments],
                timeout=self.settings.command_timeout_seconds,
                env=github_environment(self.settings),
            )
            if not result.ok:
                raise classify_failure(result, target)
            return result.stdout

        return with_retries(call, retry_on, self.settings.retry_attempts, self.settings.retry_delay_seconds)


def _variables(variables: Mapping[str, object]) -> list[str]:
    """``-F`` sends numbers as numbers; a body is passed as a string with ``-f``."""
    arguments: list[str] = []
    for name, value in variables.items():
        option = "-F" if isinstance(value, int) else "-f"
        arguments += [option, f"{name}={value}"]
    return arguments


def _thread(node: Mapping[str, Any], viewer: str) -> ReviewThread:
    nodes: Sequence[Mapping[str, Any]] = node["comments"]["nodes"]
    comments = tuple(ThreadComment(_author(item), str(item["body"])) for item in nodes)
    return ReviewThread(
        id=str(node["id"]),
        is_resolved=bool(node["isResolved"]),
        is_outdated=bool(node["isOutdated"]),
        path=node["path"],
        line=node["line"],
        comments=comments,
        answered_by_others=any(comment.author != viewer for comment in comments[1:]),
    )


def _author(comment: Mapping[str, Any]) -> str:
    """A deleted account has no author; it is nobody this tool could be."""
    author = comment.get("author")
    return str(author["login"]) if author else ""
