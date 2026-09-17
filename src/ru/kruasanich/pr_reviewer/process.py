"""Subprocess execution with mandatory timeouts and no shell."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CommandResult:
    args: tuple[str, ...]
    returncode: int | None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def first_error_line(self) -> str:
        return next((line for line in self.stderr.splitlines() if line.strip()), self.error or "no output")


type CommandRunner = Callable[..., CommandResult]


def run_command(
    args: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    input: str | None = None,
) -> CommandResult:
    """Run ``args`` without a shell; a missing executable or a timeout is reported, not raised.

    Output that is not valid UTF-8 is decoded with replacement characters.
    """
    command = tuple(args)
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            input=input,
            stdin=None if input is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return CommandResult(command, None, error=f"executable not found: {command[0]}")
    except subprocess.TimeoutExpired:
        return CommandResult(command, None, error=f"timed out after {timeout:g}s", timed_out=True)
    return CommandResult(command, completed.returncode, completed.stdout, completed.stderr)
