"""Model review: request, parsing with one retry, and normalization of findings."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from . import prompt_sections as sections
from .config import Settings
from .context_builder import ReviewContext
from .diff import FileDiff
from .errors import ReviewerError
from .llm import Conversation, LlmClient, LlmError, LlmReply
from .models import (
    DiscardedFinding,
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
WITHDRAWN_REASON = "the second opinion could not defend it from the code"
SAME_FINDING_LINES = 10
"""How far two reports of the same defect may sit apart before they count as different findings."""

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
    """Reported by the first reading and not defended by the second."""
    added: tuple[Finding, ...] = ()
    """Reported by the second opinion alone."""


def request_review(
    client: LlmClient,
    prompts: tuple[str, ...],
    verify: bool = False,
    workspace: Path | None = None,
) -> ModelReview:
    """Review every part of the change and join the readings into one.

    A change that fits is one prompt and reads as it always did. A change too large to send at
    once arrives as several, each carrying its own files; they are read separately and their
    findings are put together, so more work costs more calls instead of less review.

    ``prompts`` is a tuple rather than a sequence on purpose: a bare string is a sequence of
    characters, and passing one would read the review one letter at a time.
    """
    parts = [_read(client, prompt, verify, workspace) for prompt in prompts]
    return parts[0] if len(parts) == 1 else _joined(parts)


def _joined(parts: Sequence[ModelReview]) -> ModelReview:
    """Parts carry different files, so their findings add up; the summaries are read together."""
    first = parts[0].result
    findings = [finding for part in parts for finding in part.result.findings]
    summary = "\n\n".join(part.result.summary.strip() for part in parts if part.result.summary.strip())
    return ModelReview(
        first.model_copy(update={"findings": findings, "summary": summary}),
        tuple(reply for part in parts for reply in part.replies),
        tuple(finding for part in parts for finding in part.withdrawn),
        tuple(finding for part in parts for finding in part.added),
    )


def _read(
    client: LlmClient,
    prompt: str,
    verify: bool = False,
    workspace: Path | None = None,
) -> ModelReview:
    """Read one prompt and, when ``verify`` is set, ask a second time for an independent reading.

    The second reading happens in a new conversation that is given the findings of the first and
    not the reasoning behind them. Asking the same conversation to defend what it has just argued
    measures self-consistency: the transcript that argued for a finding continues by arguing for it
    again, and over ten runs of the earlier design exactly one finding was ever withdrawn.

    Silence is checked the same way, because a review that found nothing is making a claim about
    the code like any other. That is the expensive failure: the runs that cost the most and
    reported nothing were the ones that missed real defects.

    With ``workspace`` the model can read the repository at the head commit while it answers.
    """
    replies: list[LlmReply] = []
    with client.conversation(workspace) as conversation:
        result = _ask(conversation, prompt, replies, retry_on_invalid=True)
    if not verify:
        return ModelReview(result, tuple(replies))
    try:
        with client.conversation(workspace) as second:
            checked = _ask(second, _second_opinion(prompt, result.findings), replies, retry_on_invalid=False)
    except (ReviewError, LlmError):
        # The first review is complete and paid for. Neither an unusable second opinion nor a
        # failure of the call that carries it - a timeout, a rate limit, a lost connection - is a
        # reason to lose it; the findings stay as they were.
        return ModelReview(result, tuple(replies))
    return _merge(result, checked, replies)


def _second_opinion(prompt: str, findings: Sequence[Finding]) -> str:
    return f"{prompt}\n{sections.second_opinion(findings)}"


def _merge(first: ReviewResult, second: ReviewResult, replies: Sequence[LlmReply]) -> ModelReview:
    """Pair the two readings by place: the second speaks for the findings, the first for the summary."""
    remaining = list(second.findings)
    kept: list[Finding] = []
    withdrawn: list[Finding] = []
    for finding in first.findings:
        defended = next((item for item in remaining if item.near(finding, SAME_FINDING_LINES)), None)
        if defended is None:
            withdrawn.append(finding)
            continue
        remaining.remove(defended)
        kept.append(defended)
    result = first.model_copy(update={"findings": kept + remaining})
    return ModelReview(result, tuple(replies), tuple(withdrawn), tuple(remaining))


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
    contexts: Sequence[ReviewContext],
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
        coverage_warnings=[
            warning.render(labels(settings.review_language)) for context in contexts for warning in context.warnings
        ],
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
    """Drop findings the model itself calls weak, and findings whose location cannot mean anything.

    Where a finding sits is deliberately not a reason to drop it. The review asks the model to
    follow a change into its callers and into the code that branches on a changed type, and that
    work lands in files the pull request does not touch; dropping it here would throw away the
    answer to the question the prompt asks. Such a finding cannot carry a comment on a line, so it
    travels in the body of the review instead (see ``anchors.anchor_of``).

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
    """The verdict follows from every kept finding, whether or not it could be put on a line."""
    if any(finding.severity in (Severity.BLOCKER, Severity.HIGH) for finding in findings):
        return Verdict.REQUEST_CHANGES
    return Verdict.COMMENT if findings else Verdict.APPROVE


def _discard_reason(finding: Finding, by_path: dict[str, FileDiff], min_confidence: float) -> str | None:
    if finding.confidence < min_confidence:
        return f"confidence {finding.confidence:.2f} is below MIN_CONFIDENCE {min_confidence:.2f}"
    if finding.end_line < finding.start_line:
        return "end_line is before start_line"
    file_diff = by_path.get(finding.file)
    if file_diff is not None and file_diff.file.binary:
        return "the file is binary"
    return None
