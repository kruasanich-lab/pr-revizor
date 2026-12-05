import json
from pathlib import Path

import pytest
from git_repositories import commit, init_repository

from ru.kruasanich.pr_reviewer.llm.repository_tools import MAX_FILE_BYTES, MAX_OUTPUT_CHARS, RepositoryTools


@pytest.fixture
def tools(tmp_path: Path) -> RepositoryTools:
    root = init_repository(tmp_path / "checkout")
    commit(
        root,
        {
            "src/main/kotlin/Calc.kt": "package calc\n\nfun div(a: Int, b: Int) = a / b\n",
            "src/main/kotlin/Sum.kt": "package calc\n\nfun sum(a: Int, b: Int) = a + b\n",
            "README.md": "Calculator\n",
        },
        "files",
    )
    (tmp_path / "secret.txt").write_text("outside\n", encoding="utf-8")
    return RepositoryTools(root, timeout_seconds=10)


def call(tools: RepositoryTools, name: str, **arguments: object) -> str:
    return tools.call(name, json.dumps(arguments))


def test_file_is_read_with_line_numbers(tools: RepositoryTools) -> None:
    text = call(tools, "read_file", path="src/main/kotlin/Calc.kt")

    assert text == "1\tpackage calc\n2\t\n3\tfun div(a: Int, b: Int) = a / b"


def test_part_of_a_file_says_where_to_read_on(tools: RepositoryTools) -> None:
    text = call(tools, "read_file", path="src/main/kotlin/Calc.kt", start_line=2, max_lines=1)

    assert text == "2\t\n[1 more lines; read on from line 3]"


@pytest.mark.parametrize("path", ["../secret.txt", "/etc/passwd", ".git/config", "src/../../secret.txt"])
def test_files_outside_the_repository_are_refused(tools: RepositoryTools, path: str) -> None:
    assert call(tools, "read_file", path=path) == f"error: {path} is outside the repository"


def test_symbolic_link_out_of_the_repository_is_refused(tools: RepositoryTools) -> None:
    (tools.root / "link.txt").symlink_to(tools.root.parent / "secret.txt")

    assert call(tools, "read_file", path="link.txt") == "error: link.txt is outside the repository"


def test_directory_listing_hides_git_and_marks_directories(tools: RepositoryTools) -> None:
    assert call(tools, "list_directory") == "README.md\nsrc/"


def test_files_are_found_by_glob(tools: RepositoryTools) -> None:
    assert call(tools, "find_files", pattern="**/*.kt") == "src/main/kotlin/Calc.kt\nsrc/main/kotlin/Sum.kt"


def test_grep_prints_path_and_line(tools: RepositoryTools) -> None:
    assert call(tools, "grep", pattern="a / b") == "src/main/kotlin/Calc.kt:3:fun div(a: Int, b: Int) = a / b\n"


def test_grep_without_matches_says_so(tools: RepositoryTools) -> None:
    assert call(tools, "grep", pattern="nowhere", path="src") == "no matches"


def test_grep_outside_the_repository_is_refused(tools: RepositoryTools) -> None:
    assert call(tools, "grep", pattern="x", path="..") == "error: .. is outside the repository"


def test_grep_starting_with_a_dash_is_a_pattern_not_an_option(tools: RepositoryTools) -> None:
    assert call(tools, "grep", pattern="--output=/tmp/x") == "no matches"


def test_unknown_tool_lists_the_known_ones(tools: RepositoryTools) -> None:
    assert tools.call("write_file", "{}") == "error: unknown tool 'write_file'; available: " + (
        "read_file, list_directory, find_files, grep"
    )


def test_arguments_that_are_not_json_are_refused(tools: RepositoryTools) -> None:
    assert tools.call("read_file", "{path") == "error: arguments are not valid JSON"


def test_missing_argument_is_named(tools: RepositoryTools) -> None:
    assert tools.call("read_file", "{}") == "error: 'path' must be a non-empty string"


def test_long_output_is_cut(tools: RepositoryTools) -> None:
    (tools.root / "big.txt").write_text("x" * 100 + "\n" + "y" * MAX_OUTPUT_CHARS + "\n", encoding="utf-8")

    text = call(tools, "read_file", path="big.txt")

    assert len(text) < MAX_OUTPUT_CHARS + 100
    assert text.endswith("narrow the request]")


def test_file_over_the_size_limit_is_not_read(tools: RepositoryTools) -> None:
    (tools.root / "dump.sql").write_bytes(b"x" * (MAX_FILE_BYTES + 1))

    assert call(tools, "read_file", path="dump.sql") == (
        f"error: dump.sql is larger than {MAX_FILE_BYTES} bytes; use grep"
    )
