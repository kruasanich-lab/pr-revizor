import pytest

from ru.kruasanich.pr_reviewer.anchors import Anchor, anchor_of, commentable_lines
from ru.kruasanich.pr_reviewer.diff import parse_diff
from ru.kruasanich.pr_reviewer.models import Finding

DIFF = (
    "diff --git a/src/Service.kt b/src/Service.kt\n"
    "--- a/src/Service.kt\n+++ b/src/Service.kt\n"
    "@@ -10,4 +10,5 @@ class Service {\n a\n-b\n+c\n+d\n e\n"
    "@@ -40,2 +41,3 @@\n x\n+y\n z\n"
    "diff --git a/docs/logo.png b/docs/logo.png\nBinary files a/docs/logo.png and b/docs/logo.png differ\n"
)
FILES = parse_diff(DIFF)


def finding(**values: object) -> Finding:
    data = {
        "id": "F1",
        "severity": "medium",
        "confidence": 0.9,
        "file": "src/Service.kt",
        "start_line": 11,
        "end_line": 12,
        "title": "t",
        "problem": "p",
        "scenario": "s",
        "recommendation": "r",
        "rule_id": None,
    }
    return Finding.model_validate(data | values)


def test_only_added_and_context_lines_can_carry_a_comment() -> None:
    assert sorted(commentable_lines(FILES[0])) == [10, 11, 12, 13, 41, 42, 43]


def test_a_range_inside_one_hunk_is_kept() -> None:
    assert anchor_of(finding(start_line=11, end_line=13), FILES) == Anchor("src/Service.kt", 13, 11)


def test_a_single_line_has_no_range() -> None:
    assert anchor_of(finding(start_line=12, end_line=12), FILES) == Anchor("src/Service.kt", 12)


def test_a_range_across_hunks_falls_back_to_one_line() -> None:
    assert anchor_of(finding(start_line=11, end_line=42), FILES) == Anchor("src/Service.kt", 42)


@pytest.mark.parametrize(("wanted", "expected"), [(1, 10), (20, 13), (39, 41)])
def test_lines_beside_the_diff_snap_to_the_nearest_shown_line(wanted: int, expected: int) -> None:
    assert anchor_of(finding(start_line=wanted, end_line=wanted), FILES) == Anchor("src/Service.kt", expected)


@pytest.mark.parametrize("wanted", [100, 400])
def test_a_line_too_far_from_the_diff_is_not_anchored(wanted: int) -> None:
    """A comment moved that far would sit next to code the finding does not describe."""
    assert anchor_of(finding(start_line=wanted, end_line=wanted), FILES) is None


@pytest.mark.parametrize("path", ["src/Other.kt", "docs/logo.png"])
def test_files_without_shown_lines_cannot_be_anchored(path: str) -> None:
    assert anchor_of(finding(file=path), FILES) is None
