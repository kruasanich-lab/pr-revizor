"""Terminal output and questions. Everything else in the package is free of terminal I/O."""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Iterable, Sequence

import typer

from .config import Settings
from .doctor import CheckResult, Status
from .evaluation import CaseScore, CaseState, EvalSummary, Mark, MarkedFinding
from .models import DiffSource, FileStatus, FindingState, ReviewReport, Severity, TokenCounts
from .pipeline import (
    Confirm,
    FollowUpOutcome,
    FollowUpPublication,
    InlinePublication,
    PreparedReview,
    ReviewOutcome,
)
from .report import location

_LABEL_WIDTH = 14
_DOCTOR_LABELS = {Status.OK: "OK  ", Status.WARN: "WARN", Status.FAIL: "FAIL"}
_DIFF_SOURCES = {DiffSource.GITHUB: "the GitHub API", DiffSource.GIT: "local git"}


def notify(message: str) -> None:
    typer.echo(message, err=True)


def error(message: str) -> None:
    typer.echo(f"Error: {message}", err=True)


def confirmation(assume_yes: bool) -> Confirm:
    """Ask on the terminal; without one, only ``--yes`` confirms."""

    def confirm(question: str) -> bool:
        if assume_yes:
            return True
        if not sys.stdin.isatty():
            notify(f"{question} Pass --yes to confirm in a non-interactive run.")
            return False
        return typer.confirm(question, default=False)

    return confirm


def print_doctor(results: Iterable[CheckResult]) -> None:
    for result in results:
        typer.echo(f"[{_DOCTOR_LABELS[result.status]}] {result.name}: {result.detail}")


def print_preparation(prepared: PreparedReview, settings: Settings) -> None:
    _print_rows(_preparation_rows(prepared, settings))
    for warning in prepared.warnings:
        notify(f"Warning: {warning}")


def print_review(outcome: ReviewOutcome) -> None:
    report = outcome.report
    typer.echo("")
    _print_rows(
        [
            ("Verdict", _verdict(report)),
            ("Summary", report.summary.strip()),
            ("Findings", _findings_count(report)),
        ]
    )
    for finding in report.findings:
        typer.echo(f"  {finding.id} [{finding.severity}] {location(finding)}  {finding.title}")
    _print_rows([("Model", _model_usage(report)), *(("Saved", str(path)) for path in outcome.saved)])


def print_follow_up(outcome: FollowUpOutcome) -> None:
    report = outcome.report
    states = Counter(item.state for item in report.checked)
    typer.echo("")
    _print_rows(
        [
            ("Revisions", f"{report.previous_head_sha[:12]}..{report.head_sha[:12]}"),
            ("Summary", report.summary.strip()),
            (
                "Earlier",
                ", ".join(f"{states[state]} {state}" for state in FindingState if states[state]) or "none",
            ),
        ]
    )
    for item in report.checked:
        typer.echo(f"  {item.finding.id} [{item.state}] {location(item.finding)}  {item.finding.title}")
    if report.new_findings:
        _print_rows([("New", f"{len(report.new_findings)} introduced by the new commits")])
        for finding in report.new_findings:
            typer.echo(f"  {finding.id} [{finding.severity}] {location(finding)}  {finding.title}")
    _print_rows(
        [
            ("Model", f"{report.model}, {report.duration_seconds:.0f}s{_tokens(report.tokens)}"),
            *(("Saved", str(path)) for path in outcome.saved),
        ]
    )


def print_follow_up_publication(publication: FollowUpPublication) -> None:
    rows = [("Threads", f"{len(publication.closed)} answered and resolved")]
    if publication.discussed:
        rows.append(
            ("Left open", f"{len(publication.discussed)} answered but not resolved: somebody replied in the thread")
        )
    if publication.already_resolved:
        rows.append(("Already", f"{len(publication.already_resolved)} threads were resolved before this run"))
    if publication.unmatched:
        rows.append(("No thread", f"{len(publication.unmatched)} fixed findings were never published on a line"))
    rows += [
        ("New", f"{len(publication.new_comments)} comments on lines"),
        ("Event", publication.review.event.api_value),
        ("Published", publication.review.url),
    ]
    _print_rows(rows)


def print_comment(body: str) -> None:
    typer.echo("\nThe following comment will be published to GitHub:\n")
    typer.echo(body)
    typer.echo("")


def print_inline(publication: InlinePublication) -> None:
    if publication.review is None:
        notify("Every finding is already published on its line; nothing was added.")
        return
    counts = [f"{len(publication.posted)} on lines"]
    if publication.skipped:
        counts.append(f"{len(publication.skipped)} already published")
    if publication.unanchored:
        counts.append(f"{len(publication.unanchored)} without a line in the diff, kept in the review text")
    _print_rows(
        [
            ("Inline", ", ".join(counts)),
            ("Event", publication.review.event.api_value),
            ("Published", publication.review.url),
        ]
    )


def _preparation_rows(prepared: PreparedReview, settings: Settings) -> list[tuple[str, str]]:
    info = prepared.loaded.info
    fork = f" from fork {info.head_repository}" if info.is_cross_repository else ""
    rows = [
        ("Pull request", f"{info.repository}#{info.number} ({info.state.lower()}{', draft' if info.is_draft else ''})"),
        ("Title", info.title),
        ("Author", info.author),
        ("Branches", f"{info.head_branch} -> {info.base_branch}"),
        ("Head", f"{info.head_sha[:12]}{fork}"),
        ("Files", _files_summary(prepared)),
        ("Diff", _diff_summary(prepared)),
        ("Skills", _skills_summary(prepared, settings)),
        ("Limits", f"diff {settings.max_diff_chars} chars, context {settings.max_context_chars} chars"),
    ]
    if prepared.checks is not None:
        rows.append(("Checks", ", ".join(f"{result.task} {result.status}" for result in prepared.checks.results)))
    for number, context in enumerate(prepared.contexts, start=1):
        label = "Context" if len(prepared.contexts) == 1 else f"Part {number}/{len(prepared.contexts)}"
        rows.append(
            (
                label,
                f"{len(context.prompt)} chars; {len(context.included_files)} full files, "
                f"{len(context.omitted_files)} omitted, {len(context.excluded_files)} excluded",
            )
        )
    return rows + [("Saved", str(path)) for path in prepared.saved]


def _files_summary(prepared: PreparedReview) -> str:
    files = [file_diff.file for file_diff in prepared.loaded.files]
    statuses = Counter(file.status for file in files)
    counts = ", ".join(f"{statuses[status]} {status}" for status in FileStatus if statuses[status])
    binary = sum(file.binary for file in files)
    return f"{len(files)}" + (f": {counts}" if counts else "") + f"; {binary} binary"


def _diff_summary(prepared: PreparedReview) -> str:
    loaded = prepared.loaded
    additions = sum(file_diff.file.additions for file_diff in loaded.files)
    deletions = sum(file_diff.file.deletions for file_diff in loaded.files)
    return f"{len(loaded.diff)} chars, +{additions} -{deletions}, from {_DIFF_SOURCES[loaded.diff_source]}"


def _skills_summary(prepared: PreparedReview, settings: Settings) -> str:
    if settings.skills_dir is None:
        return "none (SKILLS_DIR is not set)"
    if not prepared.skills:
        return "none found"
    names = ", ".join(skill.name for skill in prepared.skills)
    return f"{len(prepared.skills)}: {names} ({sum(len(skill.body) for skill in prepared.skills)} chars)"


def _verdict(report: ReviewReport) -> str:
    if report.model_verdict == report.verdict:
        return str(report.verdict)
    return f"{report.verdict} (model: {report.model_verdict})"


def _findings_count(report: ReviewReport) -> str:
    severities = Counter(finding.severity for finding in report.findings)
    counts = ", ".join(f"{severities[severity]} {severity}" for severity in Severity if severities[severity])
    return f"{len(report.findings)}" + (f" ({counts})" if counts else "") + f"; {len(report.discarded)} discarded"


def _model_usage(report: ReviewReport) -> str:
    return f"{report.model}, {report.duration_seconds:.0f}s{_tokens(report.tokens)}"


def _tokens(tokens: TokenCounts | None) -> str:
    return f", {tokens.input} input / {tokens.output} output tokens" if tokens else ""


def print_evaluation(summary: EvalSummary) -> None:
    """The score, then every case, so that a number is never the only thing on screen."""
    for score in summary.scores:
        _print_case(score)
    typer.echo("")
    _print_rows(
        [
            ("Cases", _case_counts(summary)),
            ("Recall", _recall(summary)),
            ("Noise", f"{summary.repeated_noise} rejected findings reported again"),
            (
                "Unexplained",
                f"{summary.unexplained} findings match nothing marked; read them and mark each as a defect or as noise",
            ),
        ]
    )


def _print_case(score: CaseScore) -> None:
    typer.echo("")
    if score.state is CaseState.MISSING:
        typer.echo(f"{score.case.url}  no saved review; run `pr-reviewer review` for it")
        return
    if score.state is CaseState.STALE:
        reviewed = (score.reviewed_sha or "?")[:12]
        typer.echo(f"{score.case.url}  reviewed at {reviewed}, marked at {score.case.head_sha[:12]}")
        return
    typer.echo(f"{score.case.url}  {score.case.head_sha[:12]}")
    for match in score.matches:
        marked = match.marked
        state = "missed " if match.found is None else ("found  " if marked.mark is Mark.DEFECT else "noise  ")
        typer.echo(f"  {state} {marked.id} {marked.file}{_marked_lines(marked)}  {marked.summary}")
        if match.found is not None:
            typer.echo(f"          -> {match.found.id} [{match.found.severity}] {match.found.title}")
    for finding in score.unexplained:
        typer.echo(f"  new     {finding.id} [{finding.severity}] {location(finding)}  {finding.title}")


def _marked_lines(marked: MarkedFinding) -> str:
    if marked.start_line is None:
        return ""
    end = marked.end_line or marked.start_line
    return f":{marked.start_line}" if end == marked.start_line else f":{marked.start_line}-{end}"


def _case_counts(summary: EvalSummary) -> str:
    states = Counter(score.state for score in summary.scores)
    described = {
        CaseState.SCORED: "scored",
        CaseState.MISSING: "without a review",
        CaseState.STALE: "at another revision",
    }
    return ", ".join(f"{states[state]} {described[state]}" for state in CaseState if states[state]) or "none"


def _recall(summary: EvalSummary) -> str:
    if summary.recall is None:
        return "no case could be scored"
    return f"{summary.found}/{summary.defects} known defects found ({summary.recall:.0%})"


def _print_rows(rows: Sequence[tuple[str, str]]) -> None:
    for label, value in rows:
        typer.echo(f"{label:<{_LABEL_WIDTH}}{value}")
