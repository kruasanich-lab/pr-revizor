"""Local partial clones of reviewed repositories.

The reviewed checkout is never modified (in Docker it is mounted read-only). Commits are fetched
into a bare partial clone (no file contents until they are needed) under ``CACHE_DIR``.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .config import Settings
from .github_client import GitHubError, classify_failure
from .github_env import github_environment
from .process import CommandResult, CommandRunner, run_command
from .targets import PullRequestTarget

_PATHS_PER_COMMAND = 200


@dataclass(frozen=True)
class GitCache:
    settings: Settings
    run: CommandRunner = run_command
    remote_url: Callable[[str], str] | None = None
    """Builds the clone URL from ``owner/name``; defaults to HTTPS on ``GITHUB_HOST``."""

    def repository_path(self, target: PullRequestTarget) -> Path:
        return self.settings.cache_dir / "git" / self.settings.github_host / target.owner / f"{target.name}.git"

    def diff(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> str:
        """Return ``git diff base...head`` with rename detection, which matches the GitHub pull request diff."""
        path = self.fetch(target, base_sha, head_sha)
        return self._git(
            path,
            ["diff", "--no-color", "--no-ext-diff", "--find-renames", f"{base_sha}...{head_sha}"],
            target,
            self.settings.fetch_timeout_seconds,
        ).stdout

    def changes_between(self, target: PullRequestTarget, old_sha: str, new_sha: str) -> str:
        """Return ``git diff old..new``: how the revision the reader saw differs from the one now.

        Two dots, unlike ``diff``. The diff of a pull request asks what the branch adds to its
        base, which is a three-dot question. This asks a different one, and three dots would answer
        it from the merge base of the two revisions: after a rebase that is the old base commit, so
        the whole pull request and everything the rebase pulled in would arrive as "the new work".
        """
        path = self.fetch(target, old_sha, new_sha)
        return self._git(
            path,
            ["diff", "--no-color", "--no-ext-diff", "--find-renames", f"{old_sha}..{new_sha}"],
            target,
            self.settings.fetch_timeout_seconds,
        ).stdout

    def builds_on(self, target: PullRequestTarget, old_sha: str, new_sha: str) -> bool:
        """Whether ``new_sha`` still has ``old_sha`` in its history: false after a rebase or an amend."""
        path = self.fetch(target, old_sha, new_sha)
        result = self.run(
            ["git", "-C", str(path), "merge-base", "--is-ancestor", old_sha, new_sha],
            timeout=self.settings.command_timeout_seconds,
            env=github_environment(self.settings),
        )
        if result.returncode not in (0, 1):
            raise classify_failure(result, target)
        return result.returncode == 0

    def fetch(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> Path:
        """Make sure both commits and their history are in the cache; return the cache repository path."""
        path = self.repository_path(target)
        if not (path / "HEAD").is_file():
            self._create(path, target)
        head_ref, base_ref = f"refs/pull/{target.number}/head", f"refs/pr-reviewer/pull/{target.number}/base"
        expected = {head_ref: head_sha, base_ref: base_sha}
        if self._refs(path, target, expected) == expected:
            return path
        # The head commit is fetched through the pull request ref, which also covers forks.
        self._git(
            path,
            [
                "fetch",
                "--quiet",
                "--no-tags",
                "--filter=blob:none",
                "origin",
                f"+{head_ref}:{head_ref}",
                f"+{base_sha}:{base_ref}",
            ],
            target,
            self.settings.fetch_timeout_seconds,
        )
        if self._refs(path, target, expected) != expected:
            raise GitHubError(f"{target} changed while it was being fetched; run the command again")
        return path

    @contextmanager
    def worktree(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> Iterator[Path]:
        """Check out ``head_sha`` into a temporary worktree that is removed afterwards."""
        repository = self.fetch(target, base_sha, head_sha)
        with tempfile.TemporaryDirectory(prefix="pr-reviewer-worktree-") as parent:
            directory = Path(parent) / "checkout"
            self._git(
                repository,
                ["worktree", "add", "--detach", str(directory), head_sha],
                target,
                self.settings.fetch_timeout_seconds,
            )
            try:
                yield directory
            finally:
                # Best effort: a failed cleanup must not hide the result; `prune` also drops stale entries.
                for command in (["worktree", "remove", "--force", str(directory)], ["worktree", "prune"]):
                    self.run(
                        ["git", "-C", str(repository), *command],
                        timeout=self.settings.command_timeout_seconds,
                    )

    def read_files(
        self,
        target: PullRequestTarget,
        base_sha: str,
        head_sha: str,
        paths: Sequence[str],
    ) -> dict[str, str]:
        """Return the text of ``paths`` at ``head_sha``. Missing paths, submodules and binary files are skipped."""
        repository = self.fetch(target, base_sha, head_sha)
        blobs: dict[str, str] = {}
        for start in range(0, len(paths), _PATHS_PER_COMMAND):
            chunk = paths[start : start + _PATHS_PER_COMMAND]
            listing = self._git(repository, ["--literal-pathspecs", "ls-tree", "-z", head_sha, "--", *chunk], target)
            for entry in filter(None, listing.stdout.split("\0")):
                info, path = entry.split("\t", 1)
                _, object_type, oid = info.split(" ")
                if object_type == "blob":
                    blobs[path] = oid
        self._download(repository, target, head_sha, blobs.values())
        contents = {}
        for path, oid in blobs.items():
            text = self._git(repository, ["cat-file", "blob", oid], target).stdout
            if "\0" not in text:
                contents[path] = text
        return contents

    def _download(self, repository: Path, target: PullRequestTarget, head_sha: str, oids: Iterable[str]) -> None:
        """Fetch missing blobs in one request. Reading them one by one would fetch each separately."""
        wanted = set(oids)
        if not wanted:
            return
        # Walking the head tree with --missing=print lists absent blobs without downloading them.
        listing = self._git(repository, ["rev-list", "--objects", "--no-walk", "--missing=print", head_sha], target)
        missing = sorted(wanted.intersection(line[1:] for line in listing.stdout.splitlines() if line.startswith("?")))
        if not missing:
            return
        # The same request Git makes for missing objects of a partial clone, batched.
        result = self.run(
            [
                "git",
                "-C",
                str(repository),
                "-c",
                "fetch.negotiationAlgorithm=noop",
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-write-fetch-head",
                "--recurse-submodules=no",
                "--filter=blob:none",
                "--stdin",
                "origin",
            ],
            timeout=self.settings.fetch_timeout_seconds,
            env=github_environment(self.settings),
            input="\n".join(missing) + "\n",
        )
        if not result.ok:
            raise classify_failure(result, target)

    def _create(self, path: Path, target: PullRequestTarget) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        url = (self.remote_url or self._https_url)(target.repository)
        self._git(None, ["init", "--quiet", "--bare", str(path)], target)
        for key, value in (
            ("remote.origin.url", url),
            ("remote.origin.promisor", "true"),
            ("remote.origin.partialclonefilter", "blob:none"),
            # An empty helper resets helpers from other config files; gh supplies GITHUB_TOKEN or its login.
            ("credential.helper", ""),
        ):
            self._git(path, ["config", key, value], target)
        self._git(path, ["config", "--add", "credential.helper", "!gh auth git-credential"], target)

    def _refs(self, path: Path, target: PullRequestTarget, refs: dict[str, str]) -> dict[str, str]:
        # Refs are compared instead of looking objects up: in a partial clone a lookup of a missing
        # object silently downloads it from the remote.
        output = self._git(path, ["for-each-ref", "--format=%(refname) %(objectname)", *refs], target).stdout
        return dict(line.split(" ", 1) for line in output.splitlines())

    def _https_url(self, repository: str) -> str:
        return f"https://{self.settings.github_host}/{repository}.git"

    def _git(
        self,
        path: Path | None,
        args: list[str],
        target: PullRequestTarget,
        timeout: float | None = None,
    ) -> CommandResult:
        location = ["-C", str(path)] if path is not None else []
        result = self.run(
            ["git", *location, *args],
            timeout=timeout or self.settings.command_timeout_seconds,
            env=github_environment(self.settings),
        )
        if not result.ok:
            raise classify_failure(result, target)
        return result
