"""Collection of pull request metadata and diff."""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .diff import FileDiff, parse_diff
from .git_cache import GitCache
from .github_client import DiffTooLargeError, GitHubClient
from .models import DiffSource, PullRequestInfo, PullRequestSnapshot
from .targets import PullRequestTarget


@dataclass(frozen=True)
class LoadedPullRequest:
    info: PullRequestInfo
    diff: str
    files: tuple[FileDiff, ...]
    diff_source: DiffSource

    def snapshot(self) -> PullRequestSnapshot:
        return PullRequestSnapshot(
            pull_request=self.info,
            files=[file_diff.file for file_diff in self.files],
            diff_source=self.diff_source,
            diff_chars=len(self.diff),
        )


@dataclass(frozen=True)
class PullRequestLoader:
    github: GitHubClient
    git_cache: GitCache

    @classmethod
    def create(cls, settings: Settings) -> PullRequestLoader:
        return cls(GitHubClient(settings), GitCache(settings))

    def load(self, target: PullRequestTarget) -> LoadedPullRequest:
        info = self.github.pull_request(target)
        try:
            diff, source = self.github.diff(target), DiffSource.GITHUB
        except DiffTooLargeError:
            diff, source = self.git_cache.diff(target, info.base_sha, info.head_sha), DiffSource.GIT
        files = tuple(parse_diff(diff))
        info = info.model_copy(update={"changed_files": [file_diff.file.path for file_diff in files]})
        return LoadedPullRequest(info, diff, files, source)
