"""Environment for GitHub CLI and Git subprocesses."""

from __future__ import annotations

import os
from collections.abc import Mapping

from .config import Settings


def github_environment(settings: Settings, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return a non-interactive environment for ``gh`` and ``git`` with ``GITHUB_TOKEN`` passed as ``GH_TOKEN``.

    Without a token, ``gh`` falls back to its own stored login. Git authenticates through
    ``gh auth git-credential``, so it uses the same credentials.
    """
    environment = dict(os.environ if base is None else base)
    environment["GH_PROMPT_DISABLED"] = "1"
    environment["GIT_TERMINAL_PROMPT"] = "0"
    if settings.github_token is not None:
        environment["GH_TOKEN"] = settings.github_token.get_secret_value()
    return environment
