"""Local Git repositories that stand in for GitHub in tests."""

import os
import subprocess
from pathlib import Path

from ru.kruasanich.pr_reviewer.config import Settings
from ru.kruasanich.pr_reviewer.git_cache import GitCache
from ru.kruasanich.pr_reviewer.process import CommandResult, run_command

_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}


def git(repository: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *args], check=True, capture_output=True, text=True, env=os.environ | _IDENTITY
    )
    return completed.stdout.strip()


def commit(repository: Path, files: dict[str, str | None], message: str) -> str:
    """Write (or delete, for ``None``) the files and commit them; return the commit SHA."""
    for name, content in files.items():
        path = repository / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", message)
    return git(repository, "rev-parse", "HEAD")


def init_repository(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "--quiet", "--initial-branch", "main")
    return path


def publish(work: Path, remote: Path, pull_request_head: str, number: int = 7) -> Path:
    """Clone ``work`` into a bare remote that serves partial clones and ``refs/pull/<number>/head``."""
    subprocess.run(["git", "clone", "--quiet", "--bare", str(work), str(remote)], check=True)
    git(remote, "update-ref", f"refs/pull/{number}/head", pull_request_head)
    git(remote, "config", "uploadpack.allowFilter", "true")
    git(remote, "config", "uploadpack.allowAnySHA1InWant", "true")
    return remote


class CountingRunner:
    """Runs commands for real and remembers them."""

    def __init__(self) -> None:
        self.commands: list[tuple[str, ...]] = []

    def __call__(self, args: list[str], **options: object) -> CommandResult:
        self.commands.append(tuple(args))
        return run_command(args, **options)  # type: ignore[arg-type]

    def fetches(self) -> int:
        return sum("fetch" in command for command in self.commands)


def cache_for(home: Path, remote: Path, runner: CountingRunner) -> GitCache:
    settings = Settings(home=home, CACHE_DIR=home / "cache")
    return GitCache(settings, runner, remote_url=lambda _: remote.as_uri())
