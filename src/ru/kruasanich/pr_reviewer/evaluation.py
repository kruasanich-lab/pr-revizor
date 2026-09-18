"""Scoring reviews against defects a person has already confirmed.

A review tool cannot be improved by reading its own output: every change to a prompt reads like an
improvement, and the runs that matter are the ones that reported nothing. The only honest signal is
a set of pull requests whose defects are known, and the share of them a run finds.

The file of cases lives outside this repository (``PR_REVIEWER_HOME/cases.json`` by default),
because it names real pull requests and real defects.

What is measured, and what is not. Recall is measured: a defect marked in a case either appears in
the review or it does not. Precision is not, because a finding that matches nothing in the case is
usually a defect nobody wrote down yet, not a mistake. Those findings are listed for a person to
read, and once read they can be marked as noise, which is the only thing counted against the tool.

Matching is by place, not by meaning: same file, and line ranges within ``MATCH_DISTANCE``. A
review can hit the right line for the wrong reason, so a score is evidence, not a verdict, and the
report prints both texts of every match so the person can see what was paired.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .errors import ReviewerError
from .models import Finding, ReviewReport

MATCH_DISTANCE = 10
"""How far a reported line may be from the marked one and still be the same defect."""


class MissingCasesError(ReviewerError):
    """The file of evaluation cases is absent or is not a set of cases."""


class Mark(StrEnum):
    DEFECT = "defect"
    """Confirmed to be in this revision; a run that misses it loses recall."""
    NOISE = "noise"
    """Read by a person and rejected; reporting it again is the one error counted against the tool."""


class MarkedFinding(BaseModel):
    """One judgement about a revision, written by a person."""

    model_config = ConfigDict(frozen=True)

    id: str
    mark: Mark
    summary: str
    """What the defect is, in the words of whoever confirmed it."""
    file: str
    start_line: int | None = Field(default=None, ge=1)
    """``None`` matches anywhere in the file."""
    end_line: int | None = Field(default=None, ge=1)


class EvalCase(BaseModel):
    """One pull request at one revision, with what is known about it."""

    model_config = ConfigDict(frozen=True)

    url: str
    head_sha: str
    """The revision the marks were written against; a review of another revision is not comparable."""
    marked: tuple[MarkedFinding, ...]

    @property
    def defects(self) -> tuple[MarkedFinding, ...]:
        return tuple(item for item in self.marked if item.mark is Mark.DEFECT)


class EvalCases(BaseModel):
    model_config = ConfigDict(frozen=True)

    cases: tuple[EvalCase, ...]


class CaseState(StrEnum):
    SCORED = "scored"
    MISSING = "missing"
    """No saved review; run `pr-reviewer review` for this pull request first."""
    STALE = "stale"
    """The saved review is of another revision, so it cannot be scored against these marks."""


@dataclass(frozen=True)
class Match:
    """A marked finding and the reported finding paired with it, if any."""

    marked: MarkedFinding
    found: Finding | None


@dataclass(frozen=True)
class CaseScore:
    case: EvalCase
    state: CaseState
    reviewed_sha: str | None
    matches: tuple[Match, ...]
    unexplained: tuple[Finding, ...]
    """Reported and matching nothing marked: to be read, and marked as a defect or as noise."""

    @property
    def found(self) -> tuple[Match, ...]:
        return tuple(m for m in self.matches if m.marked.mark is Mark.DEFECT and m.found is not None)

    @property
    def missed(self) -> tuple[Match, ...]:
        return tuple(m for m in self.matches if m.marked.mark is Mark.DEFECT and m.found is None)

    @property
    def repeated_noise(self) -> tuple[Match, ...]:
        return tuple(m for m in self.matches if m.marked.mark is Mark.NOISE and m.found is not None)


@dataclass(frozen=True)
class EvalSummary:
    scores: tuple[CaseScore, ...]

    @property
    def scored(self) -> tuple[CaseScore, ...]:
        return tuple(score for score in self.scores if score.state is CaseState.SCORED)

    @property
    def defects(self) -> int:
        return sum(len(score.found) + len(score.missed) for score in self.scored)

    @property
    def found(self) -> int:
        return sum(len(score.found) for score in self.scored)

    @property
    def repeated_noise(self) -> int:
        return sum(len(score.repeated_noise) for score in self.scored)

    @property
    def unexplained(self) -> int:
        return sum(len(score.unexplained) for score in self.scored)

    @property
    def recall(self) -> float | None:
        """``None`` when no case could be scored, which is not the same as a recall of zero."""
        return self.found / self.defects if self.defects else None


def load_cases(path: Path) -> tuple[EvalCase, ...]:
    if not path.is_file():
        raise MissingCasesError(
            f"No evaluation cases in {path}. The file lists pull requests whose defects are known; "
            "see the evaluation section of the README for its shape."
        )
    try:
        return EvalCases.model_validate_json(path.read_text(encoding="utf-8")).cases
    except ValidationError as error:
        raise MissingCasesError(f"{path} is not a set of evaluation cases: {error.errors()[0]['msg']}") from None


def score_case(case: EvalCase, report: ReviewReport | None) -> CaseScore:
    """Pair every mark of ``case`` with a finding of ``report``, each finding used at most once."""
    if report is None:
        return CaseScore(case, CaseState.MISSING, None, (), ())
    if report.head_sha != case.head_sha:
        return CaseScore(case, CaseState.STALE, report.head_sha, (), ())
    available = list(report.findings)
    matches = []
    for marked in case.marked:
        found = _closest(marked, available)
        if found is not None:
            available.remove(found)
        matches.append(Match(marked, found))
    return CaseScore(case, CaseState.SCORED, report.head_sha, tuple(matches), tuple(available))


def score(cases: Sequence[EvalCase], reports: Sequence[ReviewReport | None]) -> EvalSummary:
    return EvalSummary(tuple(score_case(case, report) for case, report in zip(cases, reports, strict=True)))


def _closest(marked: MarkedFinding, findings: Sequence[Finding]) -> Finding | None:
    near = [(gap, finding) for finding in findings if (gap := _distance(marked, finding)) is not None]
    return min(near, key=lambda pair: pair[0], default=(0, None))[1]


def _distance(marked: MarkedFinding, finding: Finding) -> int | None:
    """Lines between the two ranges, or ``None`` when they cannot be the same defect."""
    if finding.file != marked.file:
        return None
    if marked.start_line is None:
        return 0
    start = marked.start_line
    end = marked.end_line or start
    gap = max(start - finding.end_line, finding.start_line - end, 0)
    return gap if gap <= MATCH_DISTANCE else None
