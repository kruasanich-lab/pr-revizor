import stat
from datetime import UTC, datetime
from pathlib import Path

from ru.kruasanich.pr_reviewer.comments import COMMENT_LIMIT, marker, revision_marker
from ru.kruasanich.pr_reviewer.models import DiscardedFinding, Finding, ReviewReport, Severity, Verdict
from ru.kruasanich.pr_reviewer.report import render_comment, render_markdown, report_directory, write_report_file
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget


def test_report_directory_is_separated_by_repository(tmp_path: Path) -> None:
    directory = report_directory(tmp_path, PullRequestTarget("ventrago/dap-pay", 592))

    assert directory == tmp_path / "ventrago" / "dap-pay" / "pr-592"


def test_report_files_are_private_and_written_verbatim(tmp_path: Path) -> None:
    directory = tmp_path / "ventrago" / "dap-pay" / "pr-592"

    path = write_report_file(directory, "diff.patch", "line\r\n")

    assert path.read_bytes() == b"line\r\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700


def test_report_file_is_overwritten(tmp_path: Path) -> None:
    write_report_file(tmp_path, "metadata.json", "old content")

    path = write_report_file(tmp_path, "metadata.json", "new")

    assert path.read_text(encoding="utf-8") == "new"


def review_report(summary: str = "Итог.") -> ReviewReport:
    finding = Finding(
        id="F1",
        severity=Severity.HIGH,
        confidence=0.91,
        file="src/A.kt",
        start_line=10,
        end_line=12,
        title="Повторная отправка дохода",
        problem="Проблема.",
        scenario="Сценарий.",
        recommendation="Рекомендация.",
        rule_id="integration-service-review",
    )
    return ReviewReport(
        repository="ventrago/fns-service",
        number=313,
        url="https://github.com/ventrago/fns-service/pull/313",
        head_sha="a" * 40,
        model="gpt-5.3-codex-xhigh",
        generated_at=datetime(2026, 9, 15, 17, 30, tzinfo=UTC),
        verdict=Verdict.REQUEST_CHANGES,
        model_verdict=Verdict.COMMENT,
        summary=summary,
        findings=[finding],
        discarded=[
            DiscardedFinding(
                finding=finding.model_copy(update={"start_line": 1, "end_line": 1}),
                reason="the lines are not near any changed line",
            )
        ],
        coverage_warnings=["the diff was shortened to fit MAX_DIFF_CHARS"],
        tokens=None,
        duration_seconds=12,
    )


def test_markdown_report_lists_findings_coverage_and_discarded() -> None:
    report = review_report()

    markdown = render_markdown(report)

    assert "- Verdict: **request_changes** (model: comment)" in markdown
    assert "### F1. [high] Повторная отправка дохода" in markdown
    assert "- Location: `src/A.kt:10-12`" in markdown
    assert "- Rule: integration-service-review" in markdown
    assert "**Scenario.** Сценарий." in markdown
    assert "## Coverage\n\n- the diff was shortened to fit MAX_DIFF_CHARS" in markdown
    assert "- [high] `src/A.kt:1` Повторная отправка дохода: the lines are not near any changed line" in markdown


def test_headings_follow_the_review_language() -> None:
    markdown = render_markdown(review_report(), "Russian")

    assert markdown.startswith("# Ревью ventrago/fns-service#313")
    assert "- Вердикт: **request_changes** (модель: comment)" in markdown
    assert "## Итог" in markdown
    assert "**Что сделать.** Рекомендация." in markdown
    assert "## Отброшенные замечания (1)" in markdown


def test_unknown_language_falls_back_to_english() -> None:
    assert render_markdown(review_report(), "Klingon") == render_markdown(review_report())


def test_comment_carries_the_markers_and_the_review() -> None:
    target = PullRequestTarget("ventrago/fns-service", 313)

    comment = render_comment(review_report(), target)

    assert comment.startswith(f"{marker(target)}\n{revision_marker('a' * 40)}\n")
    assert "## Review by pr-reviewer: request_changes (model: comment)" in comment
    assert "### F1. [high] Повторная отправка дохода" in comment
    assert "## Discarded findings (1)" in comment
    assert comment.endswith("The review was not approved or requested automatically._")


def test_long_comment_is_cut_to_the_github_limit() -> None:
    report = review_report(summary="о" * (COMMENT_LIMIT + 1000))

    comment = render_comment(report, PullRequestTarget("ventrago/fns-service", 313))

    assert len(comment) == COMMENT_LIMIT
    assert comment.endswith("the full review is in review.md._")


def test_russian_comment_keeps_the_markers() -> None:
    target = PullRequestTarget("ventrago/fns-service", 313)

    comment = render_comment(review_report(), target, "Russian")

    assert comment.startswith(marker(target))
    assert "## Ревью от pr-reviewer: request_changes (модель: comment)" in comment
    assert comment.endswith("Аппрув и запрос изменений не ставились._")
