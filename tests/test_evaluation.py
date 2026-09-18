import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.evaluation import (
    CaseState,
    EvalCase,
    Mark,
    MarkedFinding,
    MissingCasesError,
    load_cases,
    score,
    score_case,
)
from ru.kruasanich.pr_reviewer.models import Finding, ReviewReport, Verdict

HEAD = "a" * 40
URL = "https://github.com/acme/billing-service/pull/592"
SERVICE = "src/main/kotlin/PayoutService.kt"


def marked(**values: object) -> MarkedFinding:
    data = {"id": "E1", "mark": "defect", "summary": "Повтор платежа", "file": SERVICE, "start_line": 40}
    return MarkedFinding.model_validate(data | values)


def finding(**values: object) -> Finding:
    data = {
        "id": "F1",
        "severity": "high",
        "confidence": 0.9,
        "file": SERVICE,
        "start_line": 40,
        "end_line": 42,
        "title": "Повтор платежа",
        "problem": "p",
        "scenario": "s",
        "recommendation": "r",
        "rule_id": None,
    }
    return Finding.model_validate(data | values)


def case(*items: MarkedFinding, head_sha: str = HEAD) -> EvalCase:
    return EvalCase(url=URL, head_sha=head_sha, marked=items)


def report(*findings: Finding, head_sha: str = HEAD) -> ReviewReport:
    return ReviewReport(
        repository="acme/billing-service",
        number=592,
        url=URL,
        head_sha=head_sha,
        model="test-model",
        generated_at=datetime.now(UTC),
        verdict=Verdict.COMMENT,
        model_verdict=Verdict.COMMENT,
        summary="Итог",
        findings=list(findings),
        discarded=[],
        coverage_warnings=[],
        tokens=None,
        duration_seconds=1.0,
    )


@pytest.mark.parametrize(
    ("start_line", "end_line", "matches"),
    [(40, 42, True), (48, 50, True), (55, 60, False), (1, 3, False)],
    ids=["same lines", "within the distance", "too far below", "too far above"],
)
def test_a_defect_is_found_when_the_finding_points_near_it(start_line: int, end_line: int, matches: bool) -> None:
    scored = score_case(case(marked()), report(finding(start_line=start_line, end_line=end_line)))

    assert bool(scored.found) is matches
    assert bool(scored.missed) is not matches
    assert len(scored.unexplained) == (0 if matches else 1)


def test_a_finding_in_another_file_is_not_the_marked_defect() -> None:
    scored = score_case(case(marked()), report(finding(file="src/main/kotlin/Other.kt")))

    assert [item.marked.id for item in scored.missed] == ["E1"]
    assert [item.id for item in scored.unexplained] == ["F1"]


def test_a_mark_without_lines_matches_anywhere_in_its_file() -> None:
    scored = score_case(case(marked(start_line=None)), report(finding(start_line=900, end_line=900)))

    assert [item.marked.id for item in scored.found] == ["E1"]


def test_one_finding_cannot_close_two_marked_defects() -> None:
    """Otherwise a single lucky line would report a recall the run did not earn."""
    scored = score_case(case(marked(id="E1"), marked(id="E2")), report(finding()))

    assert [item.marked.id for item in scored.found] == ["E1"]
    assert [item.marked.id for item in scored.missed] == ["E2"]


def test_a_rejected_finding_reported_again_is_counted_as_noise() -> None:
    scored = score_case(case(marked(id="N1", mark=Mark.NOISE)), report(finding()))

    assert [item.marked.id for item in scored.repeated_noise] == ["N1"]
    assert scored.found == ()


def test_noise_that_is_not_reported_again_costs_nothing() -> None:
    scored = score_case(case(marked(id="N1", mark=Mark.NOISE)), report())

    assert scored.repeated_noise == ()
    assert scored.missed == ()


@pytest.mark.parametrize(
    ("saved", "state"),
    [(None, CaseState.MISSING), (report(head_sha="b" * 40), CaseState.STALE)],
    ids=["no review", "another revision"],
)
def test_a_case_that_cannot_be_scored_says_why(saved: ReviewReport | None, state: CaseState) -> None:
    scored = score_case(case(marked()), saved)

    assert scored.state is state
    assert (scored.matches, scored.unexplained) == ((), ())


def test_an_unscoreable_case_does_not_count_as_a_miss() -> None:
    """A review that was never run is not a review that found nothing."""
    summary = score([case(marked())], [None])

    assert summary.defects == 0
    assert summary.recall is None


def test_recall_counts_every_scored_case() -> None:
    summary = score(
        [case(marked(id="E1"), marked(id="E2", start_line=200)), case(marked(id="E3"))],
        [report(finding()), report()],
    )

    assert (summary.found, summary.defects) == (1, 3)
    assert summary.recall == pytest.approx(1 / 3)


def test_cases_are_read_from_the_file(tmp_path: Path) -> None:
    path = tmp_path / "cases.json"
    payload = {"cases": [{"url": URL, "head_sha": HEAD, "marked": [marked().model_dump(mode="json")]}]}
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert [item.url for item in load_cases(path)] == [URL]


def test_a_missing_or_malformed_case_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(MissingCasesError, match="No evaluation cases"):
        load_cases(tmp_path / "absent.json")

    path = tmp_path / "cases.json"
    path.write_text('{"cases": [{"url": "u"}]}', encoding="utf-8")
    with pytest.raises(MissingCasesError, match="not a set of evaluation cases"):
        load_cases(path)
