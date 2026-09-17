from dataclasses import dataclass, field

from ru.kruasanich.pr_reviewer.github_client import DiffTooLargeError
from ru.kruasanich.pr_reviewer.models import DiffSource, FileStatus, PullRequestInfo
from ru.kruasanich.pr_reviewer.pull_requests import PullRequestLoader
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget

TARGET = PullRequestTarget("ventrago/dap-pay", 592)
DIFF = (
    "diff --git a/src/A.kt b/src/A.kt\n--- a/src/A.kt\n+++ b/src/A.kt\n@@ -1 +1 @@\n-a\n+b\n"
    "diff --git a/src/B.kt b/src/B.kt\ndeleted file mode 100644\n--- a/src/B.kt\n+++ /dev/null\n@@ -1 +0,0 @@\n-b\n"
)
INFO = PullRequestInfo(
    number=592,
    title="Title",
    body=None,
    url="https://github.com/ventrago/dap-pay/pull/592",
    repository="ventrago/dap-pay",
    author="author",
    base_branch="develop",
    head_branch="feature",
    base_sha="a" * 40,
    head_sha="b" * 40,
    head_repository="ventrago/dap-pay",
    is_cross_repository=False,
    state="OPEN",
    is_draft=False,
    changed_file_count=2,
)


@dataclass
class FakeGitHub:
    diff_too_large: bool = False

    def pull_request(self, target: PullRequestTarget) -> PullRequestInfo:
        return INFO

    def diff(self, target: PullRequestTarget) -> str:
        if self.diff_too_large:
            raise DiffTooLargeError("too large")
        return DIFF


@dataclass
class FakeGitCache:
    calls: list[tuple[str, str]] = field(default_factory=list)

    def diff(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> str:
        self.calls.append((base_sha, head_sha))
        return DIFF


def test_pull_request_is_loaded_with_github_diff() -> None:
    cache = FakeGitCache()

    loaded = PullRequestLoader(FakeGitHub(), cache).load(TARGET)

    assert loaded.diff_source is DiffSource.GITHUB
    assert loaded.info.changed_files == ["src/A.kt", "src/B.kt"]
    assert [file_diff.file.status for file_diff in loaded.files] == [FileStatus.MODIFIED, FileStatus.DELETED]
    assert cache.calls == []


def test_too_large_diff_is_built_from_git_cache() -> None:
    cache = FakeGitCache()

    loaded = PullRequestLoader(FakeGitHub(diff_too_large=True), cache).load(TARGET)

    assert loaded.diff_source is DiffSource.GIT
    assert cache.calls == [("a" * 40, "b" * 40)]
    assert loaded.diff == DIFF


def test_snapshot_contains_files_and_diff_size() -> None:
    snapshot = PullRequestLoader(FakeGitHub(), FakeGitCache()).load(TARGET).snapshot()

    assert snapshot.diff_chars == len(DIFF)
    assert snapshot.pull_request.changed_files == ["src/A.kt", "src/B.kt"]
    assert snapshot.model_dump(mode="json")["files"][1] == {
        "path": "src/B.kt",
        "previous_path": None,
        "status": "deleted",
        "binary": False,
        "additions": 0,
        "deletions": 1,
    }
