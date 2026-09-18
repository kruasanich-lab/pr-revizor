"""Anchoring findings to lines GitHub accepts.

A review comment can only sit on a line the pull request diff shows: an added line or a context
line of a hunk. A finding may point a few lines beside one, so its range is snapped to the nearest
line of the same file that the diff contains.

Snapping is bounded. A finding about code the diff does not show - a caller in an untouched file,
an invariant far above the change - has no honest line to sit on, and moving its comment hundreds
of lines to the nearest hunk would put it next to code it does not describe. Beyond
``MAX_SNAP_DISTANCE`` the finding stays unanchored and is reported in the body of the review,
where its real location is printed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .diff import FileDiff, split_lines
from .models import Finding

MAX_SNAP_DISTANCE = 10
"""How far a comment may be moved to reach a line of the diff."""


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
    if line is None:
        return None
    start = _nearest(finding.start_line, lines)
    if start is None or start >= line or lines[start] != lines[line]:
        # GitHub takes a range only inside one hunk; otherwise the comment sits on one line.
        return Anchor(finding.file, line)
    return Anchor(finding.file, line, start)


def _nearest(wanted: int, lines: dict[int, int]) -> int | None:
    """The closest line of the diff, preferring the one below on a tie; ``None`` when all are far."""
    closest = min(lines, key=lambda line: (abs(line - wanted), line < wanted))
    return closest if abs(closest - wanted) <= MAX_SNAP_DISTANCE else None
