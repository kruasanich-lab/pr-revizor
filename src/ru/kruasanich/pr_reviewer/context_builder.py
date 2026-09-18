"""Review context: the prompt sent to the model, assembled within the configured size limits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from . import prompt_sections as sections
from .checks import ChecksReport
from .config import Settings
from .diff import FileDiff, TruncatedDiff, annotate_line_numbers, truncate_diff
from .errors import ReviewerError
from .file_selection import CollectedFiles
from .masking import mask_secrets
from .pull_requests import LoadedPullRequest
from .skills import Skill
from .threads import ReviewThread

WARNING_RESERVE = 2_000
"""Room for the omitted-files warning, which is known only after the files are placed."""


class ContextError(ReviewerError):
    """The context cannot be built within the limits."""


@dataclass(frozen=True)
class ContextWarning:
    """Something the model will not see; rendered in the language of the report."""

    code: str
    params: dict[str, object]

    def render(self, labels: Mapping[str, str]) -> str:
        return labels[self.code].format(**self.params)


@dataclass(frozen=True)
class ReviewContext:
    prompt: str
    diff: TruncatedDiff
    included_files: tuple[str, ...]
    omitted_files: tuple[str, ...]
    excluded_files: dict[str, str]
    masked_values: int

    @property
    def warnings(self) -> list[ContextWarning]:
        warnings = []
        if self.diff.truncated:
            warnings.append(
                ContextWarning(
                    "warning_diff_shortened",
                    {
                        "omitted": len(self.diff.omitted_files),
                        "partial": len(self.diff.partial_files),
                        "files": sections.listing([*self.diff.omitted_files, *self.diff.partial_files]),
                    },
                )
            )
        if self.omitted_files and not self.included_files:
            warnings.append(ContextWarning("warning_no_files", {"count": len(self.omitted_files)}))
        elif self.omitted_files:
            warnings.append(
                ContextWarning(
                    "warning_files_omitted",
                    {"count": len(self.omitted_files), "files": sections.listing(self.omitted_files)},
                )
            )
        if self.masked_values:
            warnings.append(ContextWarning("warning_masked", {"count": self.masked_values}))
        return warnings


@dataclass(frozen=True)
class Surroundings:
    """What the review knows besides the change itself, and what each of those costs the budget."""

    checks: ChecksReport | None = None
    """Results of the Gradle tasks run at the head commit."""
    threads: tuple[ReviewThread, ...] = ()
    """Review threads already open on the pull request."""
    paired: tuple[LoadedPullRequest, ...] = ()
    """Pull requests of the same task in other repositories."""


NOTHING_ELSE = Surroundings()
"""The change on its own: no checks were run, nothing is open on it, it has no other side."""


def build_context(
    loaded: LoadedPullRequest,
    collected: CollectedFiles,
    skills: Sequence[Skill],
    settings: Settings,
    surroundings: Surroundings = NOTHING_ELSE,
) -> ReviewContext:
    """Assemble the prompt in the order of the specification within ``MAX_CONTEXT_CHARS``.

    The diff takes its share of the budget first (up to ``MAX_DIFF_CHARS``), then the diffs of the
    paired pull requests, because a contract read on one side only is the defect this tool exists
    to catch. Full files fill the rest by kind, whole files only.
    """
    checks, threads = surroundings.checks, surroundings.threads
    masker = SecretMasker()
    head = "\n".join(
        [
            sections.system_prompt(),
            sections.metadata(loaded.info),
            sections.exploration() if settings.explore_repository else sections.no_tools(),
            sections.rules(skills),
            sections.validation(checks),
            sections.open_threads(threads),
            sections.changed_files(loaded.files),
        ]
    )
    tail = sections.output_requirements(settings.review_language)
    budget = settings.max_context_chars - len(head) - len(tail) - WARNING_RESERVE
    if budget <= 0:
        raise ContextError(
            f"The instructions, skills and pull request metadata take {len(head) + len(tail)} characters, "
            f"more than MAX_CONTEXT_CHARS={settings.max_context_chars}; raise the limit or select fewer skills"
        )

    diff_budget = min(settings.max_diff_chars, budget - len(sections.diff_intro()))
    diff = truncate_diff([masker.numbered_diff(file_diff) for file_diff in loaded.files], max(0, diff_budget))
    diff_text = sections.unified_diff(diff)
    paired_text = _paired_text(surroundings.paired, masker, settings, budget - len(diff_text))
    placed = place_files(collected, masker, budget - len(diff_text) - len(paired_text))

    prompt = "\n".join([head, sections.full_files(placed.blocks, placed.omitted), diff_text, paired_text, tail])
    return ReviewContext(prompt, diff, placed.included, placed.omitted, collected.excluded, masker.count)


def _paired_text(paired: Sequence[LoadedPullRequest], masker: SecretMasker, settings: Settings, budget: int) -> str:
    """Each paired diff gets an equal share, so one large pull request cannot starve the others."""
    if not paired or budget <= 0:
        return ""
    share = min(settings.max_diff_chars, budget // len(paired))
    truncated = [
        (item.info, truncate_diff([masker.numbered_diff(file_diff) for file_diff in item.files], max(0, share)))
        for item in paired
    ]
    return sections.paired_pull_requests(truncated)


@dataclass(frozen=True)
class PlacedFiles:
    blocks: tuple[str, ...]
    included: tuple[str, ...]
    omitted: tuple[str, ...]


class SecretMasker:
    """Masks secrets in everything that goes into one prompt and counts the masked values.

    One instance belongs to one prompt: the count is the number of values masked in it.
    """

    def __init__(self) -> None:
        self.count = 0

    def mask(self, text: str, path: str) -> str:
        masked = mask_secrets(text, path)
        self.count += masked.count
        return masked.text

    def numbered_diff(self, file_diff: FileDiff) -> FileDiff:
        hunks = tuple(replace(hunk, text=self.mask(hunk.text, file_diff.file.path)) for hunk in file_diff.hunks)
        return annotate_line_numbers(replace(file_diff, hunks=hunks))


def place_files(collected: CollectedFiles, masker: SecretMasker, budget: int) -> PlacedFiles:
    blocks: list[str] = []
    included: list[str] = []
    omitted: list[str] = []
    for path in sorted(collected.kinds, key=lambda path: (collected.kinds[path], path)):
        block = sections.file_block(path, masker.mask(collected.contents[path], path))
        if len(block) > budget:
            omitted.append(path)
            continue
        blocks.append(block)
        included.append(path)
        budget -= len(block)
    return PlacedFiles(tuple(blocks), tuple(included), tuple(omitted))
