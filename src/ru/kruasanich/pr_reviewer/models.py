"""Data models shared across the review pipeline."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FileStatus(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    RENAMED = "renamed"
    COPIED = "copied"


class DiffSource(StrEnum):
    GITHUB = "github"
    GIT = "git"


class ChangedFile(BaseModel):
    model_config = ConfigDict(frozen=True)

    path: str
    previous_path: str | None = None
    status: FileStatus
    binary: bool = False
    additions: int = 0
    deletions: int = 0


class PullRequestInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    number: int
    title: str
    body: str | None
    url: str
    repository: str
    author: str
    base_branch: str
    head_branch: str
    base_sha: str
    head_sha: str
    head_repository: str | None
    is_cross_repository: bool
    state: str
    is_draft: bool
    changed_file_count: int
    changed_files: list[str] = []


class PullRequestSnapshot(BaseModel):
    """Everything collected about a pull request, saved as ``metadata.json``."""

    model_config = ConfigDict(frozen=True)

    pull_request: PullRequestInfo
    files: list[ChangedFile]
    diff_source: DiffSource
    diff_chars: int


class Severity(StrEnum):
    BLOCKER = "blocker"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class Verdict(StrEnum):
    APPROVE = "approve"
    COMMENT = "comment"
    REQUEST_CHANGES = "request_changes"


class ReviewEvent(StrEnum):
    """What a review published on the lines does to the pull request.

    Requesting changes blocks the merge and overrides earlier approvals, so the choice belongs to
    the caller and the default is the harmless one.
    """

    COMMENT = "comment"
    REQUEST_CHANGES = "request-changes"
    APPROVE = "approve"
    AUTO = "auto"
    """Follows the verdict of the review. It requests changes, but it never approves by itself."""

    def for_verdict(self, verdict: Verdict) -> ReviewEvent:
        """The event that is actually submitted."""
        if self is not ReviewEvent.AUTO:
            return self
        return ReviewEvent.REQUEST_CHANGES if verdict is Verdict.REQUEST_CHANGES else ReviewEvent.COMMENT

    @property
    def api_value(self) -> str:
        """The event name of the GitHub reviews API; resolve ``AUTO`` with ``for_verdict`` first."""
        if self is ReviewEvent.AUTO:
            raise ValueError("The review event 'auto' must be resolved against the verdict before publishing")
        return self.name

    @property
    def consequence(self) -> str:
        """Names the outcome in the confirmation question, so that it is never a surprise."""
        return {
            ReviewEvent.COMMENT: "as comments",
            ReviewEvent.REQUEST_CHANGES: "requesting changes, which blocks the merge",
            ReviewEvent.APPROVE: "approving the pull request",
            ReviewEvent.AUTO: "following the verdict",
        }[self]


class Finding(BaseModel):
    """A finding as returned by the model; see ``schemas/review.schema.json``."""

    model_config = ConfigDict(frozen=True)

    id: str
    severity: Severity
    confidence: float = Field(ge=0, le=1)
    file: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    title: str
    problem: str
    scenario: str
    recommendation: str
    rule_id: str | None

    def near(self, other: Finding, distance: int) -> bool:
        """The same place: the same file, with ranges no further apart than ``distance`` lines."""
        if self.file != other.file:
            return False
        gap = max(self.start_line - other.end_line, other.start_line - self.end_line, 0)
        return gap <= distance


class ReviewResult(BaseModel):
    """The review as returned by the model. Unknown keys are ignored rather than failing the review."""

    model_config = ConfigDict(frozen=True)

    verdict: Verdict
    summary: str
    findings: list[Finding]


class DiscardedFinding(BaseModel):
    model_config = ConfigDict(frozen=True)

    finding: Finding
    reason: str


class TokenCounts(BaseModel):
    model_config = ConfigDict(frozen=True)

    input: int
    output: int


class FindingState(StrEnum):
    """What happened to an earlier finding in the commits that followed it."""

    FIXED = "fixed"
    PARTIAL = "partial"
    OPEN = "open"


class FindingRevision(BaseModel):
    """The model's judgement of one earlier finding; see ``schemas/follow-up.schema.json``."""

    model_config = ConfigDict(frozen=True)

    id: str
    state: FindingState
    evidence: str
    """What in the new code closes the finding, or what is still missing."""


class FollowUpResult(BaseModel):
    """The re-check as returned by the model."""

    model_config = ConfigDict(frozen=True)

    summary: str
    revisions: list[FindingRevision]
    new_findings: list[Finding] = []


class CheckedFinding(BaseModel):
    """An earlier finding together with its state at the new head."""

    model_config = ConfigDict(frozen=True)

    finding: Finding
    state: FindingState
    evidence: str


class ReviewReport(BaseModel):
    """The normalized review, saved as ``review.json``."""

    model_config = ConfigDict(frozen=True)

    repository: str
    number: int
    url: str
    head_sha: str
    model: str
    generated_at: datetime
    verdict: Verdict
    model_verdict: Verdict
    summary: str
    findings: list[Finding]
    discarded: list[DiscardedFinding]
    coverage_warnings: list[str]
    tokens: TokenCounts | None
    duration_seconds: float


class FollowUpReport(BaseModel):
    """The re-check of an earlier review against newer commits, saved as ``follow-up.json``."""

    model_config = ConfigDict(frozen=True)

    repository: str
    number: int
    url: str
    previous_head_sha: str
    """The revision the earlier review was written against."""
    head_sha: str
    model: str
    generated_at: datetime
    summary: str
    checked: list[CheckedFinding]
    new_findings: list[Finding]
    """Defects the newer commits introduced; they become comments of their own."""
    discarded: list[DiscardedFinding]
    tokens: TokenCounts | None
    duration_seconds: float

    @property
    def open_findings(self) -> list[CheckedFinding]:
        return [checked for checked in self.checked if checked.state is not FindingState.FIXED]

    @property
    def verdict(self) -> Verdict:
        """What the re-check means for the merge; an unfixed blocker still blocks it."""
        serious = (Severity.BLOCKER, Severity.HIGH)
        remaining = [checked.finding for checked in self.open_findings]
        if any(finding.severity in serious for finding in [*remaining, *self.new_findings]):
            return Verdict.REQUEST_CHANGES
        return Verdict.COMMENT if remaining or self.new_findings else Verdict.APPROVE
