import shutil
import subprocess
from pathlib import Path

import pytest
from git_repositories import CountingRunner, cache_for, commit, git, init_repository, publish

from ru.kruasanich.pr_reviewer.github_client import GitHubError
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TARGET = PullRequestTarget("owner/service", 7)


@pytest.fixture
def origin(tmp_path: Path) -> tuple[Path, str, str]:
    """A remote with a base branch and a pull request ref on a diverged commit."""
    work = init_repository(tmp_path / "work")
    commit(work, {"src/Service.kt": "class Service {\n    fun a() = 1\n}\n", "docs/old.md": "old\n"}, "initial")
    git(work, "checkout", "--quiet", "-b", "feature")
    head = commit(work, {"src/Service.kt": "class Service {\n    fun a() = 2\n}\n", "docs/old.md": None}, "feature")
    git(work, "checkout", "--quiet", "main")
    base = commit(work, {"README.md": "base moved on\n"}, "base")
    remote = publish(work, tmp_path / "remote.git", head)
    git(remote, "branch", "--delete", "--force", "feature")
    return remote, base, head


def test_diff_matches_three_dot_diff_of_the_pull_request(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    cache = cache_for(tmp_path, remote, CountingRunner())

    diff = cache.diff(TARGET, base, head)

    assert diff == git(remote, "diff", "--no-color", "--find-renames", f"{base}...{head}") + "\n"
    assert "README.md" not in diff
    assert "+    fun a() = 2" in diff
    assert "deleted file mode" in diff


def test_cache_is_created_under_host_owner_and_name(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    cache = cache_for(tmp_path, remote, CountingRunner())

    path = cache.fetch(TARGET, base, head)

    assert path == tmp_path / "cache" / "git" / "github.com" / "owner" / "service.git"
    assert git(path, "config", "remote.origin.partialclonefilter") == "blob:none"
    helpers = subprocess.run(
        ["git", "-C", str(path), "config", "--get-all", "credential.helper"], check=True, capture_output=True, text=True
    ).stdout
    assert helpers.splitlines() == ["", "!gh auth git-credential"]


def test_commits_already_in_cache_are_not_fetched_again(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    runner = CountingRunner()
    cache = cache_for(tmp_path, remote, runner)

    cache.fetch(TARGET, base, head)
    cache.fetch(TARGET, base, head)

    assert runner.fetches() == 1


def test_new_head_of_the_pull_request_is_fetched(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    runner = CountingRunner()
    cache = cache_for(tmp_path, remote, runner)
    cache.fetch(TARGET, base, head)
    work = tmp_path / "work"
    git(work, "checkout", "--quiet", head)
    new_head = commit(work, {"src/Service.kt": "class Service {\n    fun a() = 3\n}\n"}, "force push")
    git(work, "push", "--quiet", "--force", str(remote), f"{new_head}:refs/pull/7/head")

    diff = cache.diff(TARGET, base, new_head)

    assert runner.fetches() == 2
    assert "+    fun a() = 3" in diff


def test_files_are_read_at_head_with_one_blob_fetch(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    runner = CountingRunner()
    cache = cache_for(tmp_path, remote, runner)

    contents = cache.read_files(TARGET, base, head, ["src/Service.kt", "docs/old.md", "missing/File.kt"])

    assert contents == {"src/Service.kt": "class Service {\n    fun a() = 2\n}\n"}
    # One fetch for the commits and one batched fetch for the blobs.
    assert runner.fetches() == 2

    cache.read_files(TARGET, base, head, ["src/Service.kt"])

    assert runner.fetches() == 2


def test_binary_files_are_skipped(tmp_path: Path) -> None:
    work = init_repository(tmp_path / "work")
    base = commit(work, {"README.md": "readme\n"}, "base")
    (work / "logo.png").write_bytes(b"\x89PNG\x00\x01")
    head = commit(work, {"Name With Space.kt": "class A\n"}, "binary")
    remote = publish(work, tmp_path / "remote.git", head)

    contents = cache_for(tmp_path, remote, CountingRunner()).read_files(
        TARGET, base, head, ["logo.png", "Name With Space.kt"]
    )

    assert contents == {"Name With Space.kt": "class A\n"}


def test_worktree_checks_out_head_and_is_removed(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, head = origin
    cache = cache_for(tmp_path, remote, CountingRunner())

    with cache.worktree(TARGET, base, head) as worktree:
        checked_out = (worktree / "src" / "Service.kt").read_text(encoding="utf-8")
        assert git(worktree, "rev-parse", "HEAD") == head

    assert checked_out == "class Service {\n    fun a() = 2\n}\n"
    assert not worktree.exists()
    assert git(cache.repository_path(TARGET), "worktree", "list").count("\n") == 0


def test_head_that_moved_during_fetch_is_an_error(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    remote, base, _ = origin
    cache = cache_for(tmp_path, remote, CountingRunner())

    with pytest.raises(GitHubError, match="changed while it was being fetched"):
        cache.fetch(TARGET, base, "0" * 40)


def test_unreachable_remote_is_a_github_error(tmp_path: Path, origin: tuple[Path, str, str]) -> None:
    _, base, head = origin
    cache = cache_for(tmp_path, tmp_path / "missing.git", CountingRunner())

    with pytest.raises(GitHubError):
        cache.fetch(TARGET, base, head)
