"""The follow-up round: what the new commits did to the findings of an earlier review.

The judgement is made against the code at the new head, not against the answers of the author:
"fixed" without a commit is not fixed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import prompt_sections as sections
from .config import Settings
from .context_builder import ReviewContext, SecretMasker, place_files
from .diff import FileDiff, truncate_diff
from .errors import ReviewerError
from .file_selection import CollectedFiles
from .llm import LlmClient, LlmReply
from .models import (
    CheckedFinding,
    Finding,
    FindingRevision,
    FindingState,
    FollowUpReport,
    FollowUpResult,
    ReviewReport,
)
from .pull_requests import LoadedPullRequest
from .reviewer import ask_json, build_tokens, normalize_findings, parse_json_answer
from .skills import Skill

UNANSWERED = "the re-check did not report on this finding, so it is treated as open"


class UnchangedBranchError(ReviewerError):
    """The head of the pull request is the revision the earlier review was written against."""


@dataclass(frozen=True)
class ModelFollowUp:
    result: FollowUpResult
    replies: tuple[LlmReply, ...]


@dataclass(frozen=True)
class NewCommits:
    """What the pull request gained since the revision the earlier review was written against."""

    previous: ReviewReport
    diff: tuple[FileDiff, ...]
    rewritten: bool = False
    """The branch no longer builds on the reviewed revision, so ``diff`` also carries the base branch."""


def parse_follow_up(text: str) -> FollowUpResult:
    return parse_json_answer(text, FollowUpResult)


def request_follow_up(client: LlmClient, prompt: str, workspace: Path | None = None) -> ModelFollowUp:
    """With ``workspace`` the model can read the repository at the new head while it judges."""
    replies: list[LlmReply] = []
    with client.conversation(workspace) as conversation:
        result = ask_json(conversation, prompt, replies, parse_follow_up, retry_on_invalid=True)
    return ModelFollowUp(result, tuple(replies))


def build_follow_up_context(
    loaded: LoadedPullRequest,
    collected: CollectedFiles,
    skills: Sequence[Skill],
    commits: NewCommits,
    settings: Settings,
) -> ReviewContext:
    """The prompt of a follow-up round: the earlier findings plus the diff of the new commits."""
    previous, new_commits = commits.previous, commits.diff
    masker = SecretMasker()
    head = "\n".join(
        [
            sections.system_prompt(),
            sections.metadata(loaded.info),
            sections.exploration() if settings.explore_repository else sections.no_tools(),
            sections.follow_up_instructions(),
            sections.earlier_findings(previous.findings, previous.head_sha),
            sections.rules(skills),
            sections.changed_files(new_commits),
        ]
    )
    tail = sections.follow_up_output_requirements(settings.review_language)
    budget = settings.max_context_chars - len(head) - len(tail)
    if budget <= 0:
        raise ReviewerError(
            f"The instructions, skills and earlier findings take {len(head) + len(tail)} characters, "
            f"more than MAX_CONTEXT_CHARS={settings.max_context_chars}; raise the limit or select fewer skills"
        )
    diff = truncate_diff(
        [masker.numbered_diff(file_diff) for file_diff in new_commits],
        max(0, min(settings.max_diff_chars, budget)),
    )
    diff_text = sections.new_commits_diff(diff, previous.head_sha, loaded.info.head_sha, commits.rewritten)
    placed = place_files(collected, masker, budget - len(diff_text))
    prompt = "\n".join([head, sections.full_files(placed.blocks, placed.omitted), diff_text, tail])
    return ReviewContext(prompt, diff, placed.included, placed.omitted, collected.excluded, masker.count)


def build_follow_up_report(
    loaded: LoadedPullRequest,
    commits: NewCommits,
    follow_up: ModelFollowUp,
    model: str,
    settings: Settings,
) -> FollowUpReport:
    """Pair every earlier finding with its state; new findings are normalized against the new work."""
    previous = commits.previous
    new_findings, discarded = normalize_findings(follow_up.result.new_findings, commits.diff, settings.min_confidence)
    renumbered = [finding.model_copy(update={"id": f"N{index}"}) for index, finding in enumerate(new_findings, start=1)]
    return FollowUpReport(
        repository=loaded.info.repository,
        number=loaded.info.number,
        url=loaded.info.url,
        previous_head_sha=previous.head_sha,
        head_sha=loaded.info.head_sha,
        model=model,
        generated_at=datetime.now(UTC),
        summary=follow_up.result.summary,
        checked=_checked(previous.findings, follow_up.result.revisions),
        new_findings=renumbered,
        discarded=discarded,
        tokens=build_tokens(follow_up.replies),
        duration_seconds=sum(reply.duration_ms for reply in follow_up.replies) / 1000,
    )


def _checked(findings: Sequence[Finding], revisions: Sequence[FindingRevision]) -> list[CheckedFinding]:
    """An earlier finding the model says nothing about stays open: silence does not close a thread."""
    by_id = {revision.id: revision for revision in revisions}
    checked = []
    for finding in findings:
        revision = by_id.get(finding.id)
        state = revision.state if revision else FindingState.OPEN
        evidence = revision.evidence if revision else UNANSWERED
        checked.append(CheckedFinding(finding=finding, state=state, evidence=evidence))
    return checked
