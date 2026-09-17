"""GitHub repository names."""

from __future__ import annotations

import re

REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")


def is_valid_repository(name: str) -> bool:
    # "." and ".." pass the character check but would escape cache and report directories.
    return REPOSITORY_PATTERN.fullmatch(name) is not None and name.split("/")[1] not in (".", "..")


def repository_from_remote(url: str, host: str) -> str | None:
    """Return ``owner/name`` for a Git remote URL pointing at ``host``, otherwise ``None``.

    Credentials embedded in HTTPS URLs are accepted but never part of the result.
    """
    escaped_host = re.escape(host)
    match = re.fullmatch(
        rf"(?:git@{escaped_host}:|ssh://git@{escaped_host}(?::\d+)?/|https://(?:[^@/]+@)?{escaped_host}/)"
        r"(?P<path>[^/]+/[^/]+?)(?:\.git)?/?",
        url.strip(),
        re.IGNORECASE,
    )
    if match is None:
        return None
    path = match["path"]
    return path if is_valid_repository(path) else None
