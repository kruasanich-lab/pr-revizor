"""Choice of changed files to send to the model in full."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import IntEnum
from pathlib import PurePosixPath
from typing import Protocol

from .diff import FileDiff
from .models import ChangedFile, FileStatus
from .pull_requests import LoadedPullRequest
from .targets import PullRequestTarget

REPOSITORY_GUIDES = ("AGENTS.md", "CODE_REVIEW.md", "CLAUDE.md")

_CONTENT_SUFFIXES = {".kt", ".kts", ".java", ".sql", ".xml", ".yml", ".yaml", ".properties", ".toml", ".gradle", ".md"}
_GENERATED_DIRECTORIES = {".git", "build", ".gradle", "node_modules", "target", "out", "generated", ".idea"}
_MIGRATION_DIRECTORIES = {"db", "migration", "migrations", "changelog", "liquibase", "flyway"}
_TEST_DIRECTORIES = {"test", "testFixtures"}
_TEST_FILE = re.compile(r"(Test|Tests|IT|Spec)\.(kt|java)$")
_SENSITIVE_FILE = re.compile(
    r"(^|/)(\.env(\.[^/]*)?|[^/]*\.(pem|key|p12|pfx|jks|keystore|crt|cer|der)|id_(rsa|dsa|ecdsa|ed25519)(\.pub)?"
    r"|[^/]*credentials?[^/]*\.(json|ya?ml|properties|txt))$",
    re.IGNORECASE,
)


class FileKind(IntEnum):
    """Kinds of full files, in the order they are kept when the context is too large."""

    SOURCE = 0
    MIGRATION = 1
    CONFIGURATION = 2
    BUILD = 3
    TEST = 4
    GUIDE = 5
    DOCUMENTATION = 6


_KIND_BY_SUFFIX = {
    ".kts": FileKind.BUILD,
    ".gradle": FileKind.BUILD,
    ".toml": FileKind.BUILD,
    ".yml": FileKind.CONFIGURATION,
    ".yaml": FileKind.CONFIGURATION,
    ".properties": FileKind.CONFIGURATION,
    ".xml": FileKind.CONFIGURATION,
}

_EXCLUSIONS: tuple[tuple[str, Callable[[ChangedFile], bool]], ...] = (
    ("deleted", lambda file: file.status is FileStatus.DELETED),
    ("binary", lambda file: file.binary),
    ("may contain secrets", lambda file: _SENSITIVE_FILE.search(file.path) is not None),
    ("build output or generated file", lambda file: not _GENERATED_DIRECTORIES.isdisjoint(_directories(file.path))),
    ("unsupported file type", lambda file: PurePosixPath(file.path).suffix.lower() not in _CONTENT_SUFFIXES),
)


class FileReader(Protocol):
    def read_files(
        self, target: PullRequestTarget, base_sha: str, head_sha: str, paths: Sequence[str]
    ) -> dict[str, str]: ...


@dataclass(frozen=True)
class CollectedFiles:
    contents: dict[str, str]
    """Full text at the head revision of selected changed files and repository guides."""
    kinds: dict[str, FileKind]
    excluded: dict[str, str]
    """Changed files left out on purpose, with the reason."""


def exclusion_reason(file: ChangedFile) -> str | None:
    return next((reason for reason, applies in _EXCLUSIONS if applies(file)), None)


def file_kind(path: str) -> FileKind:
    pure = PurePosixPath(path)
    if pure.suffix.lower() == ".md":
        return FileKind.GUIDE if pure.name in REPOSITORY_GUIDES else FileKind.DOCUMENTATION
    if not _TEST_DIRECTORIES.isdisjoint(pure.parts) or _TEST_FILE.search(pure.name):
        return FileKind.TEST
    if pure.suffix.lower() == ".sql" or not _MIGRATION_DIRECTORIES.isdisjoint(pure.parts):
        return FileKind.MIGRATION
    return _KIND_BY_SUFFIX.get(pure.suffix.lower(), FileKind.SOURCE)


def collect_files(reader: FileReader, target: PullRequestTarget, loaded: LoadedPullRequest) -> CollectedFiles:
    """Read the changed files worth sending in full, and repository guides, at the head revision."""
    selected, excluded = _select(loaded.files)
    guides = {guide: FileKind.GUIDE for guide in REPOSITORY_GUIDES if guide not in selected}
    wanted = selected | guides
    info = loaded.info
    contents = reader.read_files(target, info.base_sha, info.head_sha, list(wanted))
    unreadable = {path: "binary or not a regular file" for path in selected if path not in contents}
    kinds = {path: kind for path, kind in wanted.items() if path in contents}
    return CollectedFiles(contents, kinds, excluded | unreadable)


def _select(file_diffs: Sequence[FileDiff]) -> tuple[dict[str, FileKind], dict[str, str]]:
    selected: dict[str, FileKind] = {}
    excluded: dict[str, str] = {}
    for changed in (file_diff.file for file_diff in file_diffs):
        if reason := exclusion_reason(changed):
            excluded[changed.path] = reason
        else:
            selected[changed.path] = file_kind(changed.path)
    return selected, excluded


def _directories(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parts[:-1]
