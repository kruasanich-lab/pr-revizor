"""Anchoring findings to lines GitHub accepts.

A review comment can only sit on a line the pull request diff shows: an added line or a context
line of a hunk. A finding may point a few lines beside one, so its range is snapped to the nearest
line of the same file that the diff contains.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .diff import FileDiff, split_lines
from .models import Finding


@dataclass(frozen=True)
class Anchor:
    path: str
    line: int
    """Line in the new file; always a line the diff shows."""
    start_line: int | None = None
    """Set only for a range inside one hunk, as GitHub requires."""


def commentable_lines(file_diff: FileDiff) -> dict[int, int]:
    """New-file line numbers the diff shows, mapped to the hunk they belong to."""
    lines: dict[int, int] = {}
    for index, hunk in enumerate(file_diff.hunks):
        number = hunk.new_start
        for line in split_lines(hunk.text)[1:]:
            if line.startswith(("+", " ")) or line in ("\n", ""):
                lines[number] = index
                number += 1
    return lines


def anchor_of(finding: Finding, files: Sequence[FileDiff]) -> Anchor | None:
    """Where to put the comment of ``finding``, or ``None`` when the diff shows no line of it."""
    file_diff = next((candidate for candidate in files if candidate.file.path == finding.file), None)
    if file_diff is None:
        return None
    lines = commentable_lines(file_diff)
    if not lines:
        return None
    line = _nearest(finding.end_line, lines)
    start = _nearest(finding.start_line, lines)
    if start >= line or lines[start] != lines[line]:
        # GitHub takes a range only inside one hunk; otherwise the comment sits on one line.
        return Anchor(finding.file, line)
    return Anchor(finding.file, line, start)


def _nearest(wanted: int, lines: dict[int, int]) -> int:
    return min(lines, key=lambda line: (abs(line - wanted), line))
