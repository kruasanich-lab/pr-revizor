from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.diff import DiffParseError, parse_diff, truncate_diff
from ru.kruasanich.pr_reviewer.models import ChangedFile, FileStatus

# Generated with `git diff --find-renames` on a repository covering the edge cases below.
SAMPLE = (Path(__file__).parent / "fixtures" / "sample.diff").read_text(encoding="utf-8")


def files_by_path() -> dict[str, ChangedFile]:
    return {file_diff.file.path: file_diff.file for file_diff in parse_diff(SAMPLE)}


def test_joined_file_diffs_reproduce_the_input() -> None:
    assert "".join(file_diff.text for file_diff in parse_diff(SAMPLE)) == SAMPLE


def test_every_file_is_detected_in_order() -> None:
    assert [file_diff.file.path for file_diff in parse_diff(SAMPLE)] == [
        "docs/logo.png",
        "docs/new.bin",
        "docs/removed.md",
        "docs/with space.md",
        "docs/заметки.md",
        "empty.txt",
        "run.sh",
        "src/main/kotlin/app/Keep.kt",
        "src/main/kotlin/app/Renamed.kt",
        "src/main/kotlin/app/pkg/Moved.kt",
        "src/main/resources/V1__init.sql",
    ]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/logo.png", ChangedFile(path="docs/logo.png", status=FileStatus.MODIFIED, binary=True)),
        ("docs/new.bin", ChangedFile(path="docs/new.bin", status=FileStatus.ADDED, binary=True)),
        ("docs/removed.md", ChangedFile(path="docs/removed.md", status=FileStatus.DELETED, deletions=1)),
        (
            "docs/with space.md",
            ChangedFile(path="docs/with space.md", status=FileStatus.MODIFIED, additions=1, deletions=1),
        ),
        ("docs/заметки.md", ChangedFile(path="docs/заметки.md", status=FileStatus.ADDED, additions=1)),
        ("empty.txt", ChangedFile(path="empty.txt", status=FileStatus.ADDED)),
        ("run.sh", ChangedFile(path="run.sh", status=FileStatus.MODIFIED)),
        (
            "src/main/kotlin/app/Keep.kt",
            ChangedFile(path="src/main/kotlin/app/Keep.kt", status=FileStatus.MODIFIED, additions=2, deletions=1),
        ),
        (
            "src/main/kotlin/app/Renamed.kt",
            ChangedFile(
                path="src/main/kotlin/app/Renamed.kt",
                previous_path="src/main/kotlin/app/Old.kt",
                status=FileStatus.RENAMED,
                additions=2,
                deletions=2,
            ),
        ),
        (
            "src/main/kotlin/app/pkg/Moved.kt",
            ChangedFile(
                path="src/main/kotlin/app/pkg/Moved.kt",
                previous_path="src/main/kotlin/app/Moved.kt",
                status=FileStatus.RENAMED,
            ),
        ),
        (
            "src/main/resources/V1__init.sql",
            ChangedFile(path="src/main/resources/V1__init.sql", status=FileStatus.ADDED, additions=1),
        ),
    ],
)
def test_file_details(path: str, expected: ChangedFile) -> None:
    assert files_by_path()[path] == expected


def test_hunk_ranges_are_parsed() -> None:
    keep = next(file_diff for file_diff in parse_diff(SAMPLE) if file_diff.file.path.endswith("Keep.kt"))

    (hunk,) = keep.hunks
    assert (hunk.old_start, hunk.old_count, hunk.new_start, hunk.new_count) == (1, 5, 1, 6)
    assert hunk.text.startswith("@@ -1,5 +1,6 @@\n")


def test_single_line_hunk_header_defaults_count_to_one() -> None:
    removed = next(file_diff for file_diff in parse_diff(SAMPLE) if file_diff.file.path == "docs/removed.md")

    assert (removed.hunks[0].old_count, removed.hunks[0].new_count) == (1, 0)


def test_content_lines_that_look_like_headers_stay_in_the_hunk() -> None:
    diff = (
        "diff --git a/notes.md b/notes.md\n"
        "index 1111111..2222222 100644\n"
        "--- a/notes.md\n"
        "+++ b/notes.md\n"
        "@@ -1,2 +1,2 @@\n"
        "--- a/elsewhere.md\n"
        "+++ b/elsewhere.md\n"
        " new file mode 100644\n"
    )

    (file_diff,) = parse_diff(diff)

    assert file_diff.file == ChangedFile(path="notes.md", status=FileStatus.MODIFIED, additions=1, deletions=1)
    assert file_diff.text == diff


def test_carriage_returns_in_content_are_preserved() -> None:
    diff = "diff --git a/win.txt b/win.txt\n--- a/win.txt\n+++ b/win.txt\n@@ -1 +1 @@\n-old\r\n+new\r\n"

    (file_diff,) = parse_diff(diff)

    assert file_diff.text == diff
    assert (file_diff.file.additions, file_diff.file.deletions) == (1, 1)


def test_empty_diff_has_no_files() -> None:
    assert parse_diff("") == []
    assert parse_diff("\n") == []


def test_text_that_is_not_a_git_diff_is_rejected() -> None:
    with pytest.raises(DiffParseError):
        parse_diff("<html>error</html>")


def test_diff_within_limit_is_not_truncated() -> None:
    truncated = truncate_diff(parse_diff(SAMPLE), len(SAMPLE))

    assert truncated.text == SAMPLE
    assert not truncated.truncated


def test_whole_files_are_kept_before_the_limit_and_the_rest_is_reported() -> None:
    files = parse_diff(SAMPLE)
    limit = len(files[0].text) + len(files[1].text) + 10

    truncated = truncate_diff(files, limit)

    assert truncated.text.startswith(files[0].text + files[1].text)
    assert len(truncated.text) <= limit
    assert truncated.truncated
    assert "src/main/kotlin/app/Keep.kt" in truncated.omitted_files


def test_partially_included_file_keeps_its_header_and_whole_hunks() -> None:
    diff = (
        "diff --git a/Big.kt b/Big.kt\n"
        "--- a/Big.kt\n"
        "+++ b/Big.kt\n"
        "@@ -1 +1 @@\n-a\n+b\n"
        "@@ -10 +10 @@\n" + "-" + "x" * 200 + "\n+" + "y" * 200 + "\n"
        "@@ -20 +20 @@\n-c\n+d\n"
    )
    files = parse_diff(diff)
    header = "diff --git a/Big.kt b/Big.kt\n--- a/Big.kt\n+++ b/Big.kt\n"

    truncated = truncate_diff(files, 100)

    assert truncated.text == header + "@@ -1 +1 @@\n-a\n+b\n" + "@@ -20 +20 @@\n-c\n+d\n"
    assert truncated.partial_files == ("Big.kt",)
    assert truncated.omitted_files == ()
