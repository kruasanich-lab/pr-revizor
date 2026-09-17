"""Model review: request, parsing with one retry, and normalization of findings."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from .config import Settings
from .context_builder import ReviewContext
from .diff import FileDiff, Hunk
from .errors import ReviewerError
from .llm import Conversation, LlmClient, LlmReply
from .models import (
    DiscardedFinding,
    FileStatus,
    Finding,
    ReviewReport,
    ReviewResult,
    Severity,
    TokenCounts,
    Verdict,
)
from .pull_requests import LoadedPullRequest
from .report import labels

RETRY_MESSAGE = "Return only valid JSON matching the provided schema.\nDo not use Markdown code fences."
VERIFICATION_MESSAGE = (
    "Now check every finding against the diff and the files above. Keep only the findings you can defend with an "
    "exact changed line and a concrete failure path, and drop the rest, including anything the pull request itself "
    "already documents as a known and handled risk. Correct severity, confidence and line numbers where they are "
    "wrong. Return the same JSON object with the findings that remain, without Markdown code fences."
)
WITHDRAWN_REASON = "the model withdrew it when it re-checked its findings"
NEARBY_LINES = 3
"""Findings may point this many lines outside a changed hunk ("a nearby relevant line")."""

_SEVERITY_ORDER = {severity: index for index, severity in enumerate(Severity)}
_FENCED = re.compile(r"```(?:json)?[ \t]*\n(?P<body>.*)\n```", re.DOTALL)


class ReviewParseError(ValueError):
    """The model answer is not review JSON."""


class ReviewError(ReviewerError):
    """The model did not produce a valid review."""

    def __init__(self, message: str, replies: Sequence[LlmReply]) -> None:
        super().__init__(message)
        self.replies = tuple(replies)


@dataclass(frozen=True)
class ModelReview:
    result: ReviewResult
    replies: tuple[LlmReply, ...]
    withdrawn: tuple[Finding, ...] = ()
    """Findings the model dropped when it re-checked them."""


def request_review(
    client: LlmClient,
    prompt: str,
    verify: bool = False,
    workspace: Path | None = None,
) -> ModelReview:
    """Ask for the review and, when ``verify`` is set, make the model defend its findings once.

    With ``workspace`` the model can read the repository at the head commit while it answers.
    """
    replies: list[LlmReply] = []
    with client.conversation(workspace) as conversation:
        result = _ask(conversation, prompt, replies, retry_on_invalid=True)
        if not verify or not result.findings:
            return ModelReview(result, tuple(replies))
        try:
            verified = _ask(conversation, VERIFICATION_MESSAGE, replies, retry_on_invalid=False)
        except ReviewError:
            # An unusable re-check must not lose the review; the findings stay as they were.
            return ModelReview(result, tuple(replies))
        kept = {finding.id for finding in verified.findings}
        withdrawn = tuple(finding for finding in result.findings if finding.id not in kept)
        return ModelReview(verified, tuple(replies), withdrawn)


def _ask(conversation: Conversation, message: str, replies: list[LlmReply], retry_on_invalid: bool) -> ReviewResult:
    return ask_json(conversation, message, replies, parse_review, retry_on_invalid)


def ask_json[T](
    conversation: Conversation,
    message: str,
    replies: list[LlmReply],
    parse: Callable[[str], T],
    retry_on_invalid: bool,
) -> T:
    """Send one message and parse the answer, repeating once when the answer is not valid JSON."""
    messages = [message, RETRY_MESSAGE] if retry_on_invalid else [message]
    problem = ""
    for attempt in messages:
        reply = conversation.send(attempt)
        replies.append(reply)
        try:
            return parse(reply.text)
        except ReviewParseError as error:
            problem = str(error)
    raise ReviewError(f"The model did not return a valid review after a retry: {problem}", replies)


def parse_json_answer[T](text: str, model: type[T]) -> T:
    """Parse one model answer into ``model``, tolerating Markdown code fences around the JSON."""
    candidate = text.strip()
    if fenced := _FENCED.fullmatch(candidate):
        candidate = fenced["body"]
    try:
        data = json.loads(candidate)
    except json.JSONDecodeError as error:
        raise ReviewParseError(f"invalid JSON ({error.msg} at line {error.lineno})") from None
    try:
        return TypeAdapter(model).validate_python(data)
    except ValidationError as error:
        first = error.errors()[0]
        location = ".".join(str(part) for part in first["loc"])
        raise ReviewParseError(f"JSON does not match the schema: {location}: {first['msg']}") from None


def parse_review(text: str) -> ReviewResult:
    return parse_json_answer(text, ReviewResult)


def build_report(
    loaded: LoadedPullRequest,
    context: ReviewContext,
    review: ModelReview,
    model: str,
    settings: Settings,
) -> ReviewReport:
    findings, discarded = normalize_findings(review.result.findings, loaded.files, settings.min_confidence)
    discarded += [DiscardedFinding(finding=finding, reason=WITHDRAWN_REASON) for finding in review.withdrawn]
    replies = review.replies
    return ReviewReport(
        repository=loaded.info.repository,
        number=loaded.info.number,
        url=loaded.info.url,
        head_sha=loaded.info.head_sha,
        model=model,
        generated_at=datetime.now(UTC),
        verdict=verdict_for(findings),
        model_verdict=review.result.verdict,
        summary=review.result.summary,
        findings=findings,
        discarded=discarded,
        coverage_warnings=[warning.render(labels(settings.review_language)) for warning in context.warnings],
        tokens=build_tokens(replies),
        duration_seconds=sum(reply.duration_ms for reply in replies) / 1000,
    )


def build_tokens(replies: Sequence[LlmReply]) -> TokenCounts | None:
    """``None`` when the provider reports no token counts."""
    if not any(reply.input_tokens is not None for reply in replies):
        return None
    return TokenCounts(
        input=sum(reply.input_tokens or 0 for reply in replies),
        output=sum(reply.output_tokens or 0 for reply in replies),
    )


def normalize_findings(
    findings: Sequence[Finding],
    files: Sequence[FileDiff],
    min_confidence: float,
) -> tuple[list[Finding], list[DiscardedFinding]]:
    """Drop findings below the confidence threshold, outside the pull request or away from changed lines.

    Kept findings are ordered by severity and location and renumbered F1, F2, and so on.
    """
    by_path = {file_diff.file.path: file_diff for file_diff in files}
    kept: list[Finding] = []
    discarded: list[DiscardedFinding] = []
    for finding in findings:
        reason = _discard_reason(finding, by_path, min_confidence)
        if reason is None:
            kept.append(finding)
        else:
            discarded.append(DiscardedFinding(finding=finding, reason=reason))
    kept.sort(key=lambda finding: (_SEVERITY_ORDER[finding.severity], finding.file, finding.start_line))
    renumbered = [finding.model_copy(update={"id": f"F{index}"}) for index, finding in enumerate(kept, start=1)]
    return renumbered, discarded


def verdict_for(findings: Sequence[Finding]) -> Verdict:
    """The verdict follows from the kept findings, so dropped findings cannot block a merge."""
    if any(finding.severity in (Severity.BLOCKER, Severity.HIGH) for finding in findings):
        return Verdict.REQUEST_CHANGES
    return Verdict.COMMENT if findings else Verdict.APPROVE


def _discard_reason(finding: Finding, by_path: dict[str, FileDiff], min_confidence: float) -> str | None:
    if finding.confidence < min_confidence:
        return f"confidence {finding.confidence:.2f} is below MIN_CONFIDENCE {min_confidence:.2f}"
    file_diff = by_path.get(finding.file)
    if file_diff is None:
        return "the file is not changed by the pull request"
    if finding.end_line < finding.start_line:
        return "end_line is before start_line"
    if file_diff.file.binary:
        return "the file is binary"
    if file_diff.file.status is FileStatus.DELETED:
        # Lines of a deleted file refer to the old version and cannot be checked against the new one.
        return None
    touches_change = any(
        finding.start_line <= _last_line(hunk) + NEARBY_LINES and finding.end_line >= hunk.new_start - NEARBY_LINES
        for hunk in file_diff.hunks
    )
    return None if touches_change else "the lines are not near any changed line"


def _last_line(hunk: Hunk) -> int:
    return hunk.new_start + max(hunk.new_count, 1) - 1
