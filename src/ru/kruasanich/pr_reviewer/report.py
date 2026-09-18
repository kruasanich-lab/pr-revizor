"""Report files on disk.

Reports contain source code of the reviewed repository, so they are readable by the owner only.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import ValidationError

from . import prompt_sections
from .anchors import Anchor
from .checks import ChecksReport
from .comments import COMMENT_LIMIT, inline_marker, marker, revision_marker
from .diff import FileDiff, parse_diff
from .errors import ReviewerError
from .models import CheckedFinding, DiscardedFinding, Finding, FindingState, FollowUpReport, ReviewReport
from .targets import PullRequestTarget

DEFAULT_LANGUAGE = "English"

_OWNER_ONLY_DIRECTORY = 0o700
_OWNER_ONLY_FILE = 0o600


def report_directory(reports_dir: Path, target: PullRequestTarget) -> Path:
    return reports_dir / target.owner / target.name / f"pr-{target.number}"


def write_report_file(directory: Path, name: str, content: str) -> Path:
    directory.mkdir(mode=_OWNER_ONLY_DIRECTORY, parents=True, exist_ok=True)
    path = directory / name
    path.touch(mode=_OWNER_ONLY_FILE)
    path.chmod(_OWNER_ONLY_FILE)
    path.write_text(content, encoding="utf-8", newline="")
    return path


class MissingReportError(ReviewerError):
    """There is no saved review for this pull request."""


def load_report(directory: Path) -> ReviewReport:
    """Read ``review.json`` saved by an earlier review."""
    path = directory / "review.json"
    if not path.is_file():
        raise MissingReportError(f"No saved review in {directory}; run `pr-reviewer review` first")
    try:
        return ReviewReport.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError:
        raise MissingReportError(f"{path} is not a review report") from None


def load_diff(directory: Path) -> list[FileDiff]:
    """The diff saved by an earlier run, needed to put comments on lines."""
    path = directory / "diff.patch"
    if not path.is_file():
        raise MissingReportError(f"No saved diff in {directory}; run `pr-reviewer review` first")
    return parse_diff(path.read_text(encoding="utf-8"))


def render_inline_comment(
    finding: Finding,
    target: PullRequestTarget,
    head_sha: str,
    anchor: Anchor,
    language: str = DEFAULT_LANGUAGE,
) -> str:
    """One comment on a line: the finding without the parts the line itself already shows."""
    label = labels(language)
    # The comment sits on the nearest line of the diff; say where the finding actually points when
    # that is not this line, otherwise a moved comment reads as if it were about the code under it.
    moved = anchor.line != finding.end_line or (anchor.start_line or finding.start_line) != finding.start_line
    reported = f" · {label['reported_at']}: {location(finding)}" if moved else ""
    return "\n".join(
        [
            inline_marker(target, head_sha, anchor.path, anchor.line),
            f"**[{finding.severity}] {finding.title}**",
            "",
            f"**{label['problem']}.** {finding.problem.strip()}",
            "",
            f"**{label['scenario']}.** {finding.scenario.strip()}",
            "",
            f"**{label['recommendation']}.** {finding.recommendation.strip()}",
            "",
            f"_{label['confidence']}: {finding.confidence:.2f} · "
            f"{label['rule']}: {finding.rule_id or '-'}{reported} · pr-reviewer_",
        ]
    )


def render_review_body(
    report: ReviewReport,
    target: PullRequestTarget,
    unanchored: Sequence[Finding],
    language: str = DEFAULT_LANGUAGE,
) -> str:
    """The text of the review itself: the summary plus findings that have no line in the diff."""
    label = labels(language)
    lines = [
        marker(target),
        revision_marker(report.head_sha),
        "",
        f"## {label['comment_heading']}: {report.verdict}{_model_verdict(report, label)}",
        "",
        report.summary.strip() or label["empty"],
    ]
    if unanchored:
        lines += ["", f"### {label['findings']} ({len(unanchored)})", ""]
        for finding in unanchored:
            lines += [f"- [{finding.severity}] `{location(finding)}` {finding.title}: {finding.problem.strip()}"]
    lines += ["", *_coverage(report, label), _footer(report, label)]
    return "\n".join(lines)


def render_thread_reply(checked: CheckedFinding, head_sha: str, language: str = DEFAULT_LANGUAGE) -> str:
    """The reply that closes a thread: what was verified, at which revision."""
    label = labels(language)
    return f"{label['closed_in'].format(head=head_sha[:12])} {checked.evidence.strip()}"


def render_follow_up_review_body(
    report: FollowUpReport,
    target: PullRequestTarget,
    unanchored: Sequence[Finding],
    language: str = DEFAULT_LANGUAGE,
) -> str:
    """The review of a follow-up round: what was closed, what stays open, what the fix introduced."""
    label = labels(language)
    lines = [
        marker(target),
        revision_marker(report.head_sha),
        "",
        f"## {label['follow_up_heading']}: {report.verdict}",
        "",
        report.summary.strip() or label["empty"],
    ]
    closed = [checked for checked in report.checked if checked.state is FindingState.FIXED]
    if closed:
        lines += ["", f"### {label['closed']} ({len(closed)})", ""]
        lines += [f"- {item.finding.id} {item.finding.title}: {item.evidence.strip()}" for item in closed]
    if report.open_findings:
        lines += ["", f"### {label['still_open']} ({len(report.open_findings)})", ""]
        lines += [
            f"- {item.finding.id} [{item.finding.severity}] `{location(item.finding)}` "
            f"{item.finding.title}: {item.evidence.strip()}"
            for item in report.open_findings
        ]
    if unanchored:
        lines += ["", f"### {label['new_findings']} ({len(unanchored)})", ""]
        lines += [
            f"- [{finding.severity}] `{location(finding)}` {finding.title}: {finding.problem.strip()}"
            for finding in unanchored
        ]
    footer = label["follow_up_footer"].format(
        model=report.model,
        previous=report.previous_head_sha[:12],
        head=report.head_sha[:12],
        generated=f"{report.generated_at:%Y-%m-%d %H:%M UTC}",
    )
    return "\n".join([*lines, "", f"_{footer}_"])


def checks_summary(checks: ChecksReport | None) -> str:
    if checks is None:
        return "Local Gradle checks were not run.\n"
    lines = [f"- {result.task}: {result.status} ({result.reason}); log: {result.log_file}" for result in checks.results]
    return "Local Gradle checks at the head commit:\n\n" + "\n".join(lines) + "\n"


def location(finding: Finding) -> str:
    lines = (
        str(finding.start_line)
        if finding.start_line == finding.end_line
        else f"{finding.start_line}-{finding.end_line}"
    )
    return f"{finding.file}:{lines}"


def labels(language: str) -> Mapping[str, str]:
    """Headings of the reports in ``REVIEW_LANGUAGE``; unknown languages fall back to English."""
    catalogue = json.loads(prompt_sections.resource("reports/labels.json"))
    return dict(catalogue.get(language, catalogue[DEFAULT_LANGUAGE]))


def render_markdown(report: ReviewReport, language: str = DEFAULT_LANGUAGE) -> str:
    """The review for reading, saved as ``review.md``."""
    label = labels(language)
    header = [
        f"# {label['review_of']} {report.repository}#{report.number}",
        "",
        f"- {label['pull_request']}: {report.url}",
        f"- {label['head_commit']}: `{report.head_sha}`",
        f"- {label['verdict']}: **{report.verdict}**{_model_verdict(report, label)}",
        f"- {label['model']}: {report.model}",
        f"- {label['generated']}: {report.generated_at:%Y-%m-%d %H:%M UTC}",
        "",
    ]
    return "\n".join([*header, *_body(report, label)])


def render_follow_up_markdown(report: FollowUpReport, language: str = DEFAULT_LANGUAGE) -> str:
    """The re-check for reading, saved as ``follow-up.md``."""
    label = labels(language)
    states = {state: label[f"state_{state}"] for state in FindingState}
    header = [
        f"# {label['follow_up_of']} {report.repository}#{report.number}",
        "",
        f"- {label['pull_request']}: {report.url}",
        f"- {label['previous_revision']}: `{report.previous_head_sha}`",
        f"- {label['head_commit']}: `{report.head_sha}`",
        f"- {label['model']}: {report.model}",
        f"- {label['generated']}: {report.generated_at:%Y-%m-%d %H:%M UTC}",
        "",
        f"## {label['summary']}",
        "",
        report.summary.strip() or label["empty"],
        "",
        f"## {label['earlier_findings']} ({len(report.checked)})",
        "",
    ]
    checked = [
        line
        for item in report.checked
        for line in [
            f"### {item.finding.id}. {item.finding.title}",
            "",
            f"- {label['state']}: **{states[item.state]}**",
            f"- {label['location']}: `{location(item.finding)}`",
            "",
            f"**{label['evidence']}.** {item.evidence.strip()}",
            "",
        ]
    ]
    new_findings = (
        [line for finding in report.new_findings for line in _finding_block(finding, label)]
        if report.new_findings
        else [label["no_new_findings"], ""]
    )
    footer = label["follow_up_footer"].format(
        model=report.model,
        previous=report.previous_head_sha[:12],
        head=report.head_sha[:12],
        generated=f"{report.generated_at:%Y-%m-%d %H:%M UTC}",
    )
    return "\n".join(
        [
            *header,
            *checked,
            f"## {label['new_findings']} ({len(report.new_findings)})",
            "",
            *new_findings,
            *_discarded_items(report.discarded, label),
            f"_{footer}_",
        ]
    )


def render_comment(report: ReviewReport, target: PullRequestTarget, language: str = DEFAULT_LANGUAGE) -> str:
    """One GitHub comment: the markers that identify it, the review, and what the tool did not do."""
    label = labels(language)
    footer = (
        "_"
        + label["footer"].format(
            model=report.model,
            head=report.head_sha[:12],
            generated=f"{report.generated_at:%Y-%m-%d %H:%M UTC}",
        )
        + "_"
    )
    heading = f"## {label['comment_heading']}: {report.verdict}{_model_verdict(report, label)}"
    body = "\n".join([marker(target), revision_marker(report.head_sha), "", heading, "", *_body(report, label), footer])
    if len(body) <= COMMENT_LIMIT:
        return body
    note = f"\n\n_{label['truncated']}_"
    return body[: COMMENT_LIMIT - len(note)] + note


def _footer(report: ReviewReport, label: Mapping[str, str]) -> str:
    text = label["footer"].format(
        model=report.model,
        head=report.head_sha[:12],
        generated=f"{report.generated_at:%Y-%m-%d %H:%M UTC}",
    )
    return f"_{text}_"


def _model_verdict(report: ReviewReport, label: Mapping[str, str]) -> str:
    if report.model_verdict == report.verdict:
        return ""
    return f" ({label['model_verdict']}: {report.model_verdict})"


def _body(report: ReviewReport, label: Mapping[str, str]) -> list[str]:
    return [
        f"## {label['summary']}",
        "",
        report.summary.strip() or label["empty"],
        "",
        f"## {label['findings']} ({len(report.findings)})",
        "",
        *_findings(report, label),
        *_coverage(report, label),
        *_discarded(report, label),
    ]


def _findings(report: ReviewReport, label: Mapping[str, str]) -> list[str]:
    if not report.findings:
        return [label["no_findings"], ""]
    return [line for finding in report.findings for line in _finding_block(finding, label)]


def _finding_block(finding: Finding, label: Mapping[str, str]) -> list[str]:
    return [
        f"### {finding.id}. [{finding.severity}] {finding.title}",
        "",
        f"- {label['location']}: `{location(finding)}`",
        f"- {label['confidence']}: {finding.confidence:.2f}",
        f"- {label['rule']}: {finding.rule_id or '-'}",
        "",
        f"**{label['problem']}.** " + finding.problem.strip(),
        "",
        f"**{label['scenario']}.** " + finding.scenario.strip(),
        "",
        f"**{label['recommendation']}.** " + finding.recommendation.strip(),
        "",
    ]


def _coverage(report: ReviewReport, label: Mapping[str, str]) -> list[str]:
    if not report.coverage_warnings:
        return []
    return [f"## {label['coverage']}", "", *(f"- {warning}" for warning in report.coverage_warnings), ""]


def _discarded(report: ReviewReport, label: Mapping[str, str]) -> list[str]:
    return _discarded_items(report.discarded, label)


def _discarded_items(discarded: Sequence[DiscardedFinding], label: Mapping[str, str]) -> list[str]:
    if not discarded:
        return []
    items = [
        f"- [{item.finding.severity}] `{location(item.finding)}` {item.finding.title}: {item.reason}"
        for item in discarded
    ]
    return [f"## {label['discarded']} ({len(discarded)})", "", *items, ""]
