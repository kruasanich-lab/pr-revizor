"""Parsing and size limiting of unified diffs in the ``git diff`` format used by GitHub."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from .errors import ReviewerError
from .models import ChangedFile, FileStatus

_FILE_HEADER = "diff --git "
_HUNK_HEADER = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_OCTAL_ESCAPE = re.compile(r"[0-7]{3}")
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class DiffParseError(ReviewerError):
    """The text is not a unified diff in the ``git diff`` format."""


@dataclass(frozen=True)
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    text: str


@dataclass(frozen=True)
class FileDiff:
    file: ChangedFile
    header: str
    hunks: tuple[Hunk, ...]

    @property
    def text(self) -> str:
        return self.header + "".join(hunk.text for hunk in self.hunks)


@dataclass(frozen=True)
class TruncatedDiff:
    text: str
    omitted_files: tuple[str, ...]
    partial_files: tuple[str, ...]
    budget: int = 0
    """The room the diff had; what a part of a split change has to fit into."""

    @property
    def truncated(self) -> bool:
        return bool(self.omitted_files or self.partial_files)


def parse_diff(text: str) -> list[FileDiff]:
    """Split ``text`` into per-file diffs. Joining their ``text`` reproduces the input."""
    if not text.strip():
        return []
    lines = split_lines(text)
    if not lines[0].startswith(_FILE_HEADER):
        raise DiffParseError("diff does not start with a 'diff --git' header")
    return [_parse_section(section) for section in _split_at(lines, _FILE_HEADER)]


def annotate_line_numbers(file_diff: FileDiff) -> FileDiff:
    """Prefix added and context lines with their line number in the new file; removed lines get blanks."""
    hunks = []
    for hunk in file_diff.hunks:
        header, *body = split_lines(hunk.text)
        number = hunk.new_start
        annotated = [header]
        for line in body:
            if line.startswith(("+", " ")) or line in ("\n", ""):
                annotated.append(f"{number:>6} {line}")
                number += 1
            else:
                annotated.append(f"{'':>6} {line}")
        hunks.append(replace(hunk, text="".join(annotated)))
    return replace(file_diff, hunks=tuple(hunks))


def truncate_diff(files: Sequence[FileDiff], max_chars: int) -> TruncatedDiff:
    """Keep whole files, then whole hunks with their headers, while they fit into ``max_chars``."""
    parts: list[str] = []
    omitted: list[str] = []
    partial: list[str] = []
    remaining = max_chars
    for file_diff in files:
        text = file_diff.text
        if len(text) <= remaining:
            parts.append(text)
            remaining -= len(text)
            continue
        kept = _fitting_hunks(file_diff, remaining - len(file_diff.header))
        if not kept:
            omitted.append(file_diff.file.path)
            continue
        chunk = file_diff.header + "".join(hunk.text for hunk in kept)
        parts.append(chunk)
        remaining -= len(chunk)
        partial.append(file_diff.file.path)
    return TruncatedDiff("".join(parts), tuple(omitted), tuple(partial), max_chars)


def _fitting_hunks(file_diff: FileDiff, budget: int) -> list[Hunk]:
    kept: list[Hunk] = []
    for hunk in file_diff.hunks:
        if len(hunk.text) <= budget:
            kept.append(hunk)
            budget -= len(hunk.text)
    return kept


@dataclass
class _Header:
    """File header lines between ``diff --git`` and the first hunk, read line by line."""

    lines: Sequence[str]
    status: FileStatus = FileStatus.MODIFIED
    old_path: str | None = None
    new_path: str | None = None
    binary: bool = False

    @classmethod
    def parse(cls, lines: Sequence[str]) -> _Header:
        header = cls(lines)
        for line in (line.rstrip("\n") for line in lines):
            handler = next((handler for prefix, handler in _HEADER_HANDLERS if line.startswith(prefix)), None)
            if handler is not None:
                handler(header, line)
        return header

    def added(self, _: str) -> None:
        self.status = FileStatus.ADDED

    def deleted(self, _: str) -> None:
        self.status = FileStatus.DELETED

    def renamed(self, line: str) -> None:
        self.status, self.old_path = FileStatus.RENAMED, _unquote(line.removeprefix("rename from "))

    def copied(self, line: str) -> None:
        self.status, self.old_path = FileStatus.COPIED, _unquote(line.removeprefix("copy from "))

    def destination(self, line: str) -> None:
        self.new_path = _unquote(line.split(" to ", 1)[1])

    def old_side(self, line: str) -> None:
        self.old_path = self.old_path or _side_path(line.removeprefix("--- "), "a/")

    def new_side(self, line: str) -> None:
        self.new_path = self.new_path or _side_path(line.removeprefix("+++ "), "b/")

    def binary_notice(self, line: str) -> None:
        self.binary = self.binary or line.endswith(" differ")


_HEADER_HANDLERS: tuple[tuple[str, Callable[[_Header, str], None]], ...] = (
    ("new file mode ", _Header.added),
    ("deleted file mode ", _Header.deleted),
    ("rename from ", _Header.renamed),
    ("rename to ", _Header.destination),
    ("copy from ", _Header.copied),
    ("copy to ", _Header.destination),
    ("--- ", _Header.old_side),
    ("+++ ", _Header.new_side),
    ("Binary files ", _Header.binary_notice),
)


def _parse_section(lines: list[str]) -> FileDiff:
    first_hunk = next((index for index, line in enumerate(lines) if line.startswith("@@ ")), len(lines))
    header = _Header.parse(lines[:first_hunk])
    hunks = tuple(_parse_hunk(hunk_lines) for hunk_lines in _split_at(lines[first_hunk:], "@@ "))
    body = [line for hunk in hunks for line in split_lines(hunk.text)[1:]]
    old_path, new_path = _resolve_paths(header)
    changed = ChangedFile(
        path=old_path if header.status is FileStatus.DELETED else new_path,
        previous_path=old_path if header.status in (FileStatus.RENAMED, FileStatus.COPIED) else None,
        status=header.status,
        binary=header.binary,
        additions=sum(line.startswith("+") for line in body),
        deletions=sum(line.startswith("-") for line in body),
    )
    return FileDiff(changed, "".join(header.lines), hunks)


def _split_at(lines: Sequence[str], prefix: str) -> list[list[str]]:
    """Group lines into chunks that each start with a line beginning with ``prefix``; ``lines[0]`` must be one."""
    chunks: list[list[str]] = []
    for line in lines:
        if line.startswith(prefix):
            chunks.append([])
        chunks[-1].append(line)
    return chunks


def _resolve_paths(header: _Header) -> tuple[str, str]:
    """Fill paths missing from the header lines (binary, mode-only or empty files) from ``diff --git``."""
    old_path, new_path = header.old_path, header.new_path
    if old_path is None or new_path is None:
        git_old, git_new = _paths_from_git_header(header.lines[0].rstrip("\n"))
        old_path, new_path = old_path or git_old, new_path or git_new
    return old_path, new_path


def _paths_from_git_header(line: str) -> tuple[str, str]:
    rest = line.removeprefix(_FILE_HEADER)
    if rest.startswith('"'):
        old, end = _read_quoted(rest)
        return old.removeprefix("a/"), _unquote(rest[end:].lstrip()).removeprefix("b/")
    if rest.endswith('"'):
        start = rest.rindex(' "')
        return rest[:start].removeprefix("a/"), _unquote(rest[start + 1 :]).removeprefix("b/")
    # Unquoted paths may contain spaces; without a rename both sides are the same path.
    length = (len(rest) - 5) // 2
    candidate = rest[2 : 2 + length]
    if rest == f"a/{candidate} b/{candidate}":
        return candidate, candidate
    raise DiffParseError(f"cannot read file paths from header: {line}")


def _side_path(value: str, prefix: str) -> str | None:
    # Git appends a tab after paths that contain spaces.
    path = _unquote(value.rstrip("\t"))
    return None if path == "/dev/null" else path.removeprefix(prefix)


def _unquote(value: str) -> str:
    return _read_quoted(value)[0] if value.startswith('"') else value


def _read_quoted(value: str) -> tuple[str, int]:
    """Decode a C-style quoted path starting at ``value[0]``; return it and the index after the quote."""
    result = bytearray()
    index = 1
    while index < len(value):
        char = value[index]
        if char == '"':
            return result.decode("utf-8", errors="replace"), index + 1
        if char != "\\":
            result.extend(char.encode("utf-8"))
            index += 1
        elif _OCTAL_ESCAPE.match(value, index + 1):
            result.append(int(value[index + 1 : index + 4], 8))
            index += 4
        else:
            result.append(_ESCAPES.get(value[index + 1 : index + 2], ord("\\")))
            index += 2
    raise DiffParseError(f"unterminated quoted path: {value}")


def _parse_hunk(lines: list[str]) -> Hunk:
    match = _HUNK_HEADER.match(lines[0])
    if match is None:
        raise DiffParseError(f"invalid hunk header: {lines[0].rstrip()}")
    old_start, old_count, new_start, new_count = match.groups()
    return Hunk(
        old_start=int(old_start),
        old_count=int(old_count) if old_count is not None else 1,
        new_start=int(new_start),
        new_count=int(new_count) if new_count is not None else 1,
        text="".join(lines),
    )


def split_lines(text: str) -> list[str]:
    """Split on ``\\n`` only, keeping line endings; ``str.splitlines`` would also split on ``\\r`` in content."""
    return re.findall(r"[^\n]*\n|[^\n]+$", text)
