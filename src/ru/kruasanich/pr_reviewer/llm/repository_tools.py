from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..process import CommandRunner, run_command

MAX_LINES = 2000
DEFAULT_LINES = 400
MAX_OUTPUT_CHARS = 60_000
MAX_LISTED = 500
MAX_FILE_BYTES = 5_000_000

type ToolSchema = dict[str, Any]


def _schema(name: str, description: str, properties: dict[str, Any], required: tuple[str, ...]) -> ToolSchema:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(required)},
        },
    }


_PATH = {"type": "string", "description": "Path relative to the repository root"}

SCHEMAS: tuple[ToolSchema, ...] = (
    _schema(
        "read_file",
        f"Read a file of the repository at the head commit, with line numbers; at most {MAX_LINES} lines per call",
        {
            "path": _PATH,
            "start_line": {"type": "integer", "description": "First line to read, from 1"},
            "max_lines": {"type": "integer", "description": f"How many lines to read, {DEFAULT_LINES} by default"},
        },
        ("path",),
    ),
    _schema(
        "list_directory",
        "List the entries of a directory of the repository; directories end with /",
        {"path": _PATH},
        (),
    ),
    _schema(
        "find_files",
        "Find tracked files by a glob pattern such as **/*Service.kt",
        {"pattern": {"type": "string", "description": "Glob pattern relative to the repository root"}},
        ("pattern",),
    ),
    _schema(
        "grep",
        "Search tracked text files for an extended regular expression; prints path:line:text",
        {
            "pattern": {"type": "string", "description": "Extended regular expression"},
            "path": {"type": "string", "description": "Directory or file to search, the whole repository by default"},
            "ignore_case": {"type": "boolean"},
        },
        ("pattern",),
    ),
)


class ToolRefusalError(Exception):
    pass


@dataclass(frozen=True)
class RepositoryTools:
    root: Path
    timeout_seconds: float
    run: CommandRunner = run_command

    def call(self, name: str, arguments: str) -> str:
        tool = self._tools().get(name)
        if tool is None:
            return f"error: unknown tool '{name}'; available: {', '.join(self._tools())}"
        try:
            parsed = json.loads(arguments or "{}")
            if not isinstance(parsed, dict):
                raise ToolRefusalError("arguments must be a JSON object")
            return _clipped(tool(parsed))
        except json.JSONDecodeError:
            return "error: arguments are not valid JSON"
        except ToolRefusalError as refusal:
            return f"error: {refusal}"

    def _tools(self) -> Mapping[str, Callable[[dict[str, Any]], str]]:
        return {
            "read_file": self._read_file,
            "list_directory": self._list_directory,
            "find_files": self._find_files,
            "grep": self._grep,
        }

    def _read_file(self, arguments: dict[str, Any]) -> str:
        path = self._inside(_text(arguments, "path"))
        if not path.is_file():
            raise ToolRefusalError(f"{_text(arguments, 'path')} is not a file")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ToolRefusalError(f"{_text(arguments, 'path')} is larger than {MAX_FILE_BYTES} bytes; use grep")
        start = max(_number(arguments, "start_line", 1), 1)
        count = min(max(_number(arguments, "max_lines", DEFAULT_LINES), 1), MAX_LINES)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        shown = lines[start - 1 : start - 1 + count]
        numbered = "\n".join(f"{number}\t{line}" for number, line in enumerate(shown, start))
        rest = len(lines) - (start - 1 + len(shown))
        return numbered + (f"\n[{rest} more lines; read on from line {start + len(shown)}]" if rest > 0 else "")

    def _list_directory(self, arguments: dict[str, Any]) -> str:
        directory = self._inside(_text(arguments, "path", "."))
        if not directory.is_dir():
            raise ToolRefusalError(f"{_text(arguments, 'path', '.')} is not a directory")
        entries = sorted(
            f"{entry.name}/" if entry.is_dir() else entry.name for entry in directory.iterdir() if entry.name != ".git"
        )
        return "\n".join(entries[:MAX_LISTED]) or "(empty)"

    def _find_files(self, arguments: dict[str, Any]) -> str:
        pattern = _text(arguments, "pattern")
        found = self._git(["ls-files", "-z", "--", f":(glob){pattern}"])
        names = [name for name in found.split("\0") if name]
        return "\n".join(names[:MAX_LISTED]) or "no files match"

    def _grep(self, arguments: dict[str, Any]) -> str:
        scope = self._inside(_text(arguments, "path", "."))
        flags = ["-i"] if arguments.get("ignore_case") is True else []
        relative = scope.relative_to(self.root.resolve()).as_posix() or "."
        found = self._git(["grep", "-n", "-I", "-E", *flags, "-e", _text(arguments, "pattern"), "--", relative])
        return found or "no matches"

    def _git(self, args: list[str]) -> str:
        result = self.run(["git", *args], timeout=self.timeout_seconds, cwd=self.root)
        if result.timed_out:
            raise ToolRefusalError(f"git {args[0]} took longer than {self.timeout_seconds:g} seconds")
        if result.returncode == 1 and not result.stderr.strip():
            return ""
        if not result.ok:
            raise ToolRefusalError(result.first_error_line)
        return result.stdout

    def _inside(self, relative: str) -> Path:
        root = self.root.resolve()
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or ".git" in path.relative_to(root).parts:
            raise ToolRefusalError(f"{relative} is outside the repository")
        return path


def _text(arguments: dict[str, Any], name: str, default: str | None = None) -> str:
    value = arguments.get(name, default)
    if not isinstance(value, str) or not value.strip():
        raise ToolRefusalError(f"'{name}' must be a non-empty string")
    return value


def _number(arguments: dict[str, Any], name: str, default: int) -> int:
    value = arguments.get(name, default)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _clipped(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n[output cut at {MAX_OUTPUT_CHARS} characters; narrow the request]"
