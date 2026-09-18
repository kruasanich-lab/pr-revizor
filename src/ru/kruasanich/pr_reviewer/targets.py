"""Resolution of the pull request to review from a number or URL and ``--repo``."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import Settings
from .errors import ReviewerError
from .local_repository import find_local_repository
from .process import CommandRunner
from .repository import is_valid_repository

MAX_PULL_REQUEST_NUMBER = 2**31 - 1


class TargetError(ReviewerError):
    """The pull request reference or repository is invalid or cannot be determined."""


@dataclass(frozen=True)
class PullRequestTarget:
    repository: str
    number: int

    @property
    def owner(self) -> str:
        """Owner for paths. GitHub ignores the case of names, so one repository gets one directory."""
        return self.repository.lower().split("/")[0]

    @property
    def name(self) -> str:
        return self.repository.lower().split("/")[1]

    def __str__(self) -> str:
        return f"{self.repository}#{self.number}"


def resolve_target(
    reference: str,
    repository: str | None,
    settings: Settings,
    run: CommandRunner,
) -> PullRequestTarget:
    """Resolve ``reference`` (``123``, ``#123`` or a pull request URL) to a repository and number.

    The repository comes from the URL, then ``repository`` (``--repo``), then the ``origin``
    remote of the local checkout.
    """
    if repository is not None and not is_valid_repository(repository):
        raise TargetError(f"Invalid repository name: {repository!r}; expected owner/name")
    url_repository, number = _parse_reference(reference.strip(), settings.github_host)
    if url_repository is not None:
        if repository is not None and repository.lower() != url_repository.lower():
            raise TargetError(f"--repo {repository} does not match the pull request URL ({url_repository})")
        return PullRequestTarget(url_repository, number)
    if repository is not None:
        return PullRequestTarget(repository, number)
    local = find_local_repository(settings.repository_path, settings.github_host, run, settings.command_timeout_seconds)
    if local is None or local.name is None:
        raise TargetError(
            f"Cannot determine the repository from {settings.repository_path}; "
            "pass --repo owner/name or a pull request URL"
        )
    return PullRequestTarget(local.name, number)


def linked_pull_requests(text: str, host: str, self_target: PullRequestTarget) -> tuple[PullRequestTarget, ...]:
    """Pull requests the text links to, in order, without repeats and without ``self_target``.

    The text is a pull request description, which is untrusted: these are reported to the user as
    something they may want to include, never fetched on their own.
    """
    pattern = rf"https?://{re.escape(host)}/([\w.-]+/[\w.-]+)/pull/(\d+)"
    found: list[PullRequestTarget] = []
    for repository, number in re.findall(pattern, text or "", re.IGNORECASE):
        if not is_valid_repository(repository) or not 1 <= int(number) <= MAX_PULL_REQUEST_NUMBER:
            continue
        target = PullRequestTarget(repository, int(number))
        if target != self_target and target not in found:
            found.append(target)
    return tuple(found)


def _parse_reference(reference: str, host: str) -> tuple[str | None, int]:
    if match := re.fullmatch(r"#?(\d+)", reference):
        return None, _number(match[1])
    url = re.fullmatch(
        rf"https?://{re.escape(host)}/(?P<repository>[^/]+/[^/]+)/pull/(?P<number>\d+)(?:[/?#].*)?",
        reference,
        re.IGNORECASE,
    )
    if url is None:
        raise TargetError(f"Expected a pull request number or a URL like https://{host}/owner/name/pull/123")
    if not is_valid_repository(url["repository"]):
        raise TargetError(f"Invalid repository in pull request URL: {url['repository']!r}")
    return url["repository"], _number(url["number"])


def _number(value: str) -> int:
    number = int(value)
    if not 1 <= number <= MAX_PULL_REQUEST_NUMBER:
        raise TargetError(f"Invalid pull request number: {value}")
    return number
