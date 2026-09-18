import json
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.github_client import GitHubError
from ru.kruasanich.pr_reviewer.process import CommandResult
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget
from ru.kruasanich.pr_reviewer.threads import ThreadClient

TARGET = PullRequestTarget("ventrago/DAP-Server", 7709)
VIEWER = "Kruasanich"


class FakeGh:
    """Answers `gh api graphql` calls and records the query and the variables of each."""

    def __init__(self, pages: list[dict[str, object]] | None = None) -> None:
        self.pages = pages or [{"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}]
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, args: list[str], *, timeout: float, env: dict[str, str] | None = None) -> CommandResult:
        command = tuple(args)
        self.calls.append(command)
        if command[4].lstrip().startswith("query=\nmutation") or "mutation(" in command[4]:
            return CommandResult(command, 0, stdout=json.dumps({"data": {}}))
        queries = len([call for call in self.calls if "query(" in call[4]])
        page = self.pages[min(queries - 1, len(self.pages) - 1)]
        return CommandResult(
            command,
            0,
            stdout=json.dumps(
                {"data": {"viewer": {"login": VIEWER}, "repository": {"pullRequest": {"reviewThreads": page}}}}
            ),
        )

    def query(self, index: int = 0) -> str:
        return self.calls[index][4]

    def variables(self, index: int = 0) -> dict[str, str]:
        """The `-f name=value` pairs that follow the query itself."""
        arguments = self.calls[index][5:]
        return dict(pair.split("=", 1) for pair in arguments[1::2])


def client(tmp_path: Path, gh: FakeGh) -> ThreadClient:
    return ThreadClient(Settings(home=tmp_path, GITHUB_TOKEN="ghp_token", RETRY_DELAY_SECONDS=0), gh)


def thread(
    identifier: str, body: str, resolved: bool = False, replies: list[tuple[str, str]] | None = None
) -> dict[str, object]:
    comments = [{"body": body, "author": {"login": VIEWER}}]
    comments += [{"body": text, "author": {"login": login}} for login, text in replies or []]
    return {
        "id": identifier,
        "isResolved": resolved,
        "isOutdated": False,
        "path": "src/A.kt",
        "line": 12,
        "comments": {"nodes": comments},
    }


def page(*threads: dict[str, object], cursor: str | None = None) -> dict[str, object]:
    return {"nodes": list(threads), "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor}}


def test_threads_are_read_with_their_state_and_first_comment(tmp_path: Path) -> None:
    gh = FakeGh([page(thread("T1", "<!-- pr-reviewer: marker -->\nfinding", resolved=True))])

    threads = client(tmp_path, gh).threads(TARGET)

    assert [(item.id, item.is_resolved, item.path, item.line) for item in threads] == [("T1", True, "src/A.kt", 12)]
    assert threads[0].carries("<!-- pr-reviewer: marker -->")
    assert not threads[0].carries("<!-- pr-reviewer: another -->")
    # GitHub ignores the case of repository names, and the tool lower-cases them everywhere.
    assert gh.variables() == {"owner": "ventrago", "name": "dap-server", "number": "7709"}


@pytest.mark.parametrize(
    ("replies", "answered"),
    [
        ([], False),
        ([(VIEWER, "Закрыто в abc1234")], False),
        ([("subbbotin", "Так задумано")], True),
        ([(VIEWER, "Закрыто"), ("subbbotin", "Нет, подожди")], True),
    ],
    ids=["nobody replied", "only this tool replied", "somebody replied", "somebody replied after the tool"],
)
def test_a_thread_knows_whether_somebody_is_talking_in_it(
    tmp_path: Path, replies: list[tuple[str, str]], answered: bool
) -> None:
    """A thread with a reply is a conversation, and this tool is only one side of it."""
    gh = FakeGh([page(thread("T1", "finding", replies=replies))])

    threads = client(tmp_path, gh).threads(TARGET)

    assert threads[0].answered_by_others is answered


def test_every_page_of_threads_is_read(tmp_path: Path) -> None:
    gh = FakeGh([page(thread("T1", "first"), cursor="CURSOR"), page(thread("T2", "second"))])

    threads = client(tmp_path, gh).threads(TARGET)

    assert [item.id for item in threads] == ["T1", "T2"]
    assert gh.variables(1)["cursor"] == "CURSOR"


def test_a_thread_without_comments_is_not_matched_by_a_marker(tmp_path: Path) -> None:
    gh = FakeGh([page({**thread("T1", ""), "comments": {"nodes": []}})])

    assert not client(tmp_path, gh).threads(TARGET)[0].carries("<!-- pr-reviewer: marker -->")


def test_a_reply_and_a_resolve_are_sent_as_mutations(tmp_path: Path) -> None:
    gh = FakeGh()
    threads = client(tmp_path, gh)

    threads.reply(TARGET, "T1", "Закрыто в `abc`: строка 2")
    threads.resolve(TARGET, "T1")

    assert "addPullRequestReviewThreadReply" in gh.query(0)
    assert gh.variables(0) == {"thread": "T1", "body": "Закрыто в `abc`: строка 2"}
    assert "resolveReviewThread" in gh.query(1)
    assert gh.variables(1) == {"thread": "T1"}


def test_an_unexpected_response_is_an_error(tmp_path: Path) -> None:
    def odd(args: list[str], **_: object) -> CommandResult:
        return CommandResult(tuple(args), 0, stdout=json.dumps({"errors": [{"message": "nope"}]}))

    with pytest.raises(GitHubError, match="Unexpected response"):
        client(tmp_path, odd).threads(TARGET)
