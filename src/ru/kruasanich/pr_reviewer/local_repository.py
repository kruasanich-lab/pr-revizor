"""Detection of the local Git checkout and its GitHub repository."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .process import CommandRunner
from .repository import repository_from_remote


@dataclass(frozen=True)
class LocalRepository:
    root: Path
    name: str | None
    """``owner/name`` of the ``origin`` remote on the configured host, if any."""


def find_local_repository(path: Path, host: str, run: CommandRunner, timeout: float) -> LocalRepository | None:
    toplevel = run(["git", "-C", str(path), "rev-parse", "--show-toplevel"], timeout=timeout)
    if not toplevel.ok:
        return None
    root = Path(toplevel.stdout.strip())
    remote = run(["git", "-C", str(root), "remote", "get-url", "origin"], timeout=timeout)
    return LocalRepository(root, repository_from_remote(remote.stdout, host) if remote.ok else None)
