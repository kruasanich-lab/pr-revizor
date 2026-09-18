from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.process import CommandResult
from ru.kruasanich.pr_reviewer.targets import (
    PullRequestTarget,
    TargetError,
    linked_pull_requests,
    resolve_target,
)


def settings(tmp_path: Path) -> Settings:
    return Settings(home=tmp_path, REPOSITORY_PATH=tmp_path)


def runner_with_remote(root: Path, remote: str | None):
    def run(args: list[str], *, timeout: float, **_: object) -> CommandResult:
        command = tuple(args)
        if command == ("git", "-C", str(root), "rev-parse", "--show-toplevel"):
            return CommandResult(command, 0, stdout=f"{root}\n")
        if command == ("git", "-C", str(root), "remote", "get-url", "origin") and remote is not None:
            return CommandResult(command, 0, stdout=remote)
        return CommandResult(command, 128, stderr="fatal")

    return run


def no_git(args: list[str], *, timeout: float, **_: object) -> CommandResult:
    return CommandResult(tuple(args), 128, stderr="fatal: not a git repository")


@pytest.mark.parametrize(
    "reference",
    [
        "https://github.com/ventrago/dap-pay/pull/592",
        "https://github.com/ventrago/dap-pay/pull/592/files",
        "https://github.com/ventrago/dap-pay/pull/592#discussion_r1",
        "https://github.com/ventrago/dap-pay/pull/592?w=1",
        "  https://GITHUB.com/ventrago/dap-pay/pull/592  ",
    ],
)
def test_url_gives_repository_and_number(tmp_path: Path, reference: str) -> None:
    assert resolve_target(reference, None, settings(tmp_path), no_git) == PullRequestTarget("ventrago/dap-pay", 592)


def test_matching_repo_option_is_accepted_with_url(tmp_path: Path) -> None:
    target = resolve_target(
        "https://github.com/ventrago/dap-pay/pull/5", "Ventrago/Dap-Pay", settings(tmp_path), no_git
    )

    assert target == PullRequestTarget("ventrago/dap-pay", 5)


def test_conflicting_repo_option_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(TargetError, match="does not match"):
        resolve_target("https://github.com/ventrago/dap-pay/pull/5", "ventrago/smb-service", settings(tmp_path), no_git)


@pytest.mark.parametrize("reference", ["592", "#592"])
def test_number_uses_repo_option(tmp_path: Path, reference: str) -> None:
    assert resolve_target(reference, "ventrago/dap-pay", settings(tmp_path), no_git) == PullRequestTarget(
        "ventrago/dap-pay", 592
    )


def test_number_uses_local_origin_remote(tmp_path: Path) -> None:
    run = runner_with_remote(tmp_path, "git@github.com:ventrago/dap-pay.git\n")

    assert resolve_target("7", None, settings(tmp_path), run) == PullRequestTarget("ventrago/dap-pay", 7)


@pytest.mark.parametrize(
    "run_factory", [lambda _: no_git, lambda root: runner_with_remote(root, "git@gitlab.com:a/b.git")]
)
def test_number_without_detectable_repository_is_rejected(tmp_path: Path, run_factory) -> None:
    with pytest.raises(TargetError, match="--repo"):
        resolve_target("7", None, settings(tmp_path), run_factory(tmp_path))


@pytest.mark.parametrize(
    "reference",
    [
        "0",
        "2147483648",
        "12a",
        "https://gitlab.com/ventrago/dap-pay/pull/1",
        "https://github.com/ventrago/dap-pay/issues/1",
        "https://github.com/ventrago/../pull/1",
        "https://github.com/ventrago/dap-pay/pull/1;rm",
    ],
)
def test_invalid_references_are_rejected(tmp_path: Path, reference: str) -> None:
    with pytest.raises(TargetError):
        resolve_target(reference, "ventrago/dap-pay", settings(tmp_path), no_git)


@pytest.mark.parametrize("repository", ["dap-pay", "ventrago/dap-pay/extra", "ventrago/..", "ventrago/dap pay"])
def test_invalid_repo_option_is_rejected(tmp_path: Path, repository: str) -> None:
    with pytest.raises(TargetError, match="Invalid repository"):
        resolve_target("1", repository, settings(tmp_path), no_git)


def test_paths_ignore_the_case_of_the_repository_name() -> None:
    target = PullRequestTarget("ventrago/DAP-Server", 7701)

    assert (target.owner, target.name) == ("ventrago", "dap-server")
    assert str(target) == "ventrago/DAP-Server#7701"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("", []),
        ("see https://github.com/ventrago/DAP-Server/pull/7728", ["ventrago/DAP-Server#7728"]),
        (
            "https://github.com/a/b/pull/1 and https://github.com/a/b/pull/1 again",
            ["a/b#1"],
        ),
        ("https://github.com/ventrago/fns-service/pull/330", []),
        ("https://github.com/a/b/issues/5 https://gitlab.com/a/b/pull/7", []),
    ],
    ids=["empty", "one link", "repeats collapse", "itself is skipped", "not a pull request of this host"],
)
def test_pull_requests_linked_from_a_description(body: str, expected: list[str]) -> None:
    """The description is untrusted: these are offered to the user, never fetched on their own."""
    self_target = PullRequestTarget("ventrago/fns-service", 330)

    linked = linked_pull_requests(body, "github.com", self_target)

    assert [str(target) for target in linked] == expected
