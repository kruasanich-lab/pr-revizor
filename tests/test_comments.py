import json
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.comments import (
    CommentPublisher,
    InlineComment,
    inline_marker,
    marker,
    revision_marker,
)
from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.github_client import GitHubError, RepositoryNotAccessibleError
from ru.kruasanich.pr_reviewer.models import ReviewEvent, Verdict
from ru.kruasanich.pr_reviewer.process import CommandResult
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget

TARGET = PullRequestTarget("ventrago/fns-service", 313)
COMMENTS_PATH = "repos/ventrago/fns-service/issues/313/comments"
PULL_COMMENTS_PATH = "repos/ventrago/fns-service/pulls/313/comments"
REVIEWS_PATH = "repos/ventrago/fns-service/pulls/313/reviews"


class FakeGh:
    """Answers `gh api` calls by the path argument and records what was sent."""

    def __init__(
        self,
        login: str = "Kruasanich",
        comments: list[dict[str, object]] | None = None,
        inline: list[dict[str, object]] | None = None,
    ) -> None:
        self.login = login
        self.comments = comments or []
        self.inline = inline or []
        self.calls: list[tuple[tuple[str, ...], str | None]] = []

    def __call__(
        self, args: list[str], *, timeout: float, env: dict[str, str] | None = None, input: str | None = None
    ) -> CommandResult:
        command = tuple(args)
        self.calls.append((command, input))
        if "user" in command:
            return CommandResult(command, 0, stdout=f"{self.login}\n")
        if PULL_COMMENTS_PATH in command and "--method" not in command:
            return CommandResult(command, 0, stdout="".join(f"{json.dumps(item)}\n" for item in self.inline))
        if REVIEWS_PATH in command:
            url = "https://github.com/ventrago/fns-service/pull/313#pullrequestreview-1"
            return CommandResult(command, 0, stdout=json.dumps({"id": 1, "html_url": url}))
        if COMMENTS_PATH in command and "--method" not in command:
            return CommandResult(command, 0, stdout="".join(f"{json.dumps(item)}\n" for item in self.comments))
        method = command[command.index("--method") + 1]
        identifier = 5688526542 if method == "POST" else int(command[-3].rsplit("/", 1)[1])
        url = f"https://github.com/ventrago/fns-service/pull/313#issuecomment-{identifier}"
        return CommandResult(command, 0, stdout=json.dumps({"id": identifier, "html_url": url}))

    def sent_bodies(self) -> list[str]:
        return [json.loads(payload)["body"] for _, payload in self.calls if payload]

    def sent_review(self) -> dict[str, object]:
        return next(json.loads(payload) for command, payload in self.calls if payload and REVIEWS_PATH in command)

    def methods(self) -> list[str]:
        return [command[command.index("--method") + 1] for command, _ in self.calls if "--method" in command]


def publisher(tmp_path: Path, gh: FakeGh) -> CommentPublisher:
    return CommentPublisher(Settings(home=tmp_path, GITHUB_TOKEN="ghp_token", RETRY_DELAY_SECONDS=0), gh)


def comment(identifier: int, login: str, body: str) -> dict[str, object]:
    return {"id": identifier, "login": login, "body": body}


def test_first_review_creates_a_comment(tmp_path: Path) -> None:
    gh = FakeGh(comments=[comment(1, "subbbotin", "Looks good to me")])

    published = publisher(tmp_path, gh).publish(TARGET, "review body")

    assert (published.updated, published.url.endswith("#issuecomment-5688526542")) == (False, True)
    assert gh.methods() == ["POST"]
    assert gh.sent_bodies() == ["review body"]
    assert any("--input" in command for command, _ in gh.calls)


def test_later_review_updates_the_comment_of_this_tool(tmp_path: Path) -> None:
    body = f"{marker(TARGET)}\n{revision_marker('a' * 40)}\nold review"
    gh = FakeGh(comments=[comment(1, "subbbotin", "note"), comment(42, "Kruasanich", body)])

    published = publisher(tmp_path, gh).publish(TARGET, "new review")

    assert published.updated
    assert gh.methods() == ["PATCH"]
    assert "issues/comments/42" in " ".join(gh.calls[-1][0])
    assert gh.sent_bodies() == ["new review"]


def test_comments_of_other_users_and_other_pull_requests_are_ignored(tmp_path: Path) -> None:
    other_pull_request = marker(PullRequestTarget("ventrago/fns-service", 999))
    gh = FakeGh(
        comments=[
            comment(1, "someone-else", marker(TARGET)),
            comment(2, "Kruasanich", f"{other_pull_request}\nreview of another pull request"),
        ]
    )

    assert publisher(tmp_path, gh).existing_comment(TARGET) is None


def test_the_newest_own_comment_is_updated(tmp_path: Path) -> None:
    gh = FakeGh(comments=[comment(7, "Kruasanich", marker(TARGET)), comment(9, "Kruasanich", marker(TARGET))])

    assert publisher(tmp_path, gh).existing_comment(TARGET) == 9


def test_github_failures_are_reported_as_typed_errors(tmp_path: Path) -> None:
    def failing(args: list[str], **_: object) -> CommandResult:
        return CommandResult(tuple(args), 1, stderr="gh: Not Found (HTTP 404)")

    with pytest.raises(RepositoryNotAccessibleError):
        publisher(tmp_path, failing).publish(TARGET, "review body")


def test_unexpected_api_response_is_an_error(tmp_path: Path) -> None:
    def odd(args: list[str], **_: object) -> CommandResult:
        return CommandResult(tuple(args), 0, stdout="" if "user" in args else "not json")

    with pytest.raises(GitHubError, match="Unexpected response"):
        publisher(tmp_path, odd).publish(TARGET, "review body")


class TimingOutGh(FakeGh):
    """Every write times out: GitHub may or may not have applied it."""

    def __call__(
        self, args: list[str], *, timeout: float, env: dict[str, str] | None = None, input: str | None = None
    ) -> CommandResult:
        if "--method" in args and args[args.index("--method") + 1] == "POST":
            self.calls.append((tuple(args), input))
            return CommandResult(tuple(args), None, error="timed out", timed_out=True)
        return super().__call__(args, timeout=timeout, env=env, input=input)


def test_a_review_that_may_have_been_posted_is_not_posted_again(tmp_path: Path) -> None:
    """A lost answer says nothing about whether GitHub applied the call; a repeat would duplicate the review."""
    gh = TimingOutGh()

    with pytest.raises(GitHubError, match="did not respond in time"):
        publisher(tmp_path, gh).publish_review(TARGET, "a" * 40, "body", [])

    assert gh.methods() == ["POST"]


def test_a_comment_that_may_have_been_posted_is_not_posted_again(tmp_path: Path) -> None:
    gh = TimingOutGh()

    with pytest.raises(GitHubError, match="did not respond in time"):
        publisher(tmp_path, gh).publish(TARGET, "body")

    assert gh.methods() == ["POST"]


def test_the_marker_ignores_the_case_of_the_repository_name() -> None:
    assert marker(PullRequestTarget("ventrago/DAP-Server", 7701)) == "<!-- pr-reviewer: ventrago/dap-server#7701 -->"


def test_a_review_carries_the_comments_on_lines_and_comments_by_default(tmp_path: Path) -> None:
    gh = FakeGh()
    comments = [
        InlineComment("src/A.kt", 42, "first"),
        InlineComment("src/B.kt", 17, "second", start_line=15),
    ]

    published = publisher(tmp_path, gh).publish_review(TARGET, "a" * 40, "summary", comments)

    assert (published.comments, published.url.endswith("#pullrequestreview-1")) == (2, True)
    review = gh.sent_review()
    assert (review["event"], review["commit_id"], review["body"]) == ("COMMENT", "a" * 40, "summary")
    assert review["comments"] == [
        {"path": "src/A.kt", "line": 42, "side": "RIGHT", "body": "first"},
        {"path": "src/B.kt", "line": 17, "side": "RIGHT", "body": "second", "start_line": 15, "start_side": "RIGHT"},
    ]


def test_the_chosen_event_is_sent_and_reported_back(tmp_path: Path) -> None:
    gh = FakeGh()

    published = publisher(tmp_path, gh).publish_review(
        TARGET, "a" * 40, "summary", [InlineComment("src/A.kt", 42, "first")], ReviewEvent.REQUEST_CHANGES
    )

    assert gh.sent_review()["event"] == "REQUEST_CHANGES"
    assert published.event is ReviewEvent.REQUEST_CHANGES


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (Verdict.REQUEST_CHANGES, ReviewEvent.REQUEST_CHANGES),
        (Verdict.COMMENT, ReviewEvent.COMMENT),
        (Verdict.APPROVE, ReviewEvent.COMMENT),
    ],
)
def test_auto_follows_the_verdict_but_never_approves(verdict: Verdict, expected: ReviewEvent) -> None:
    assert ReviewEvent.AUTO.for_verdict(verdict) is expected


@pytest.mark.parametrize("event", [ReviewEvent.COMMENT, ReviewEvent.REQUEST_CHANGES, ReviewEvent.APPROVE])
def test_an_explicit_event_ignores_the_verdict(event: ReviewEvent) -> None:
    assert event.for_verdict(Verdict.REQUEST_CHANGES) is event


def test_auto_cannot_reach_the_api_unresolved() -> None:
    with pytest.raises(ValueError, match="must be resolved"):
        _ = ReviewEvent.AUTO.api_value


def test_markers_of_earlier_inline_comments_are_collected(tmp_path: Path) -> None:
    mine = inline_marker(TARGET, "a" * 40, "src/A.kt", 42)
    gh = FakeGh(
        inline=[
            {"id": 1, "login": "Kruasanich", "body": f"{mine}\n**[high] finding**"},
            {"id": 2, "login": "subbbotin", "body": "a human comment"},
        ]
    )

    assert publisher(tmp_path, gh).published_inline_markers(TARGET) == {mine}
