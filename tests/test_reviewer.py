import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from ru.kruasanich.pr_reviewer.diff import parse_diff
from ru.kruasanich.pr_reviewer.llm import LlmError, LlmReply
from ru.kruasanich.pr_reviewer.models import Finding, Severity, Verdict
from ru.kruasanich.pr_reviewer.reviewer import (
    RETRY_MESSAGE,
    ReviewError,
    ReviewParseError,
    normalize_findings,
    parse_review,
    request_review,
    verdict_for,
)

DIFF = (
    "diff --git a/src/Service.kt b/src/Service.kt\n--- a/src/Service.kt\n+++ b/src/Service.kt\n"
    "@@ -40,3 +40,4 @@\n a\n-b\n+c\n+d\n e\n"
    "diff --git a/src/Old.kt b/src/Old.kt\ndeleted file mode 100644\n--- a/src/Old.kt\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n"
    "diff --git a/img.png b/img.png\nBinary files a/img.png and b/img.png differ\n"
)
FILES = parse_diff(DIFF)


def finding(**values: object) -> Finding:
    data = {
        "id": "X",
        "severity": "medium",
        "confidence": 0.9,
        "file": "src/Service.kt",
        "start_line": 41,
        "end_line": 42,
        "title": "Проблема",
        "problem": "p",
        "scenario": "s",
        "recommendation": "r",
        "rule_id": None,
    }
    return Finding.model_validate(data | values)


def review_json(findings: list[Finding], verdict: str = "comment") -> str:
    return json.dumps(
        {"verdict": verdict, "summary": "Итог", "findings": [f.model_dump(mode="json") for f in findings]}
    )


class ScriptedClient:
    model = "test-model"

    def __init__(self, answers: list[str | Exception]) -> None:
        self.answers = answers
        self.messages: list[str] = []
        self.workspace: Path | None = None
        self.conversations = 0

    @contextmanager
    def conversation(self, workspace: Path | None = None) -> Iterator["ScriptedClient"]:
        self.workspace = workspace
        self.conversations += 1
        yield self

    def send(self, message: str) -> LlmReply:
        self.messages.append(message)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LlmReply(answer, input_tokens=100, output_tokens=10, duration_ms=1500)


def test_plain_and_fenced_json_are_parsed() -> None:
    text = review_json([finding()])

    assert parse_review(text).summary == "Итог"
    assert parse_review(f"```json\n{text}\n```").findings[0].title == "Проблема"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("I reviewed the code and it looks good.", "invalid JSON"),
        ('{"verdict": "maybe", "summary": "", "findings": []}', "verdict"),
        ('{"verdict": "approve", "summary": "", "findings": [{"id": "F1"}]}', "findings.0"),
    ],
)
def test_invalid_answers_are_rejected(text: str, message: str) -> None:
    with pytest.raises(ReviewParseError, match=message):
        parse_review(text)


def test_valid_answer_needs_one_message() -> None:
    client = ScriptedClient([review_json([])])

    review = request_review(client, ("PROMPT",))

    assert client.messages == ["PROMPT"]
    assert review.result.verdict is Verdict.COMMENT


def test_invalid_answer_is_retried_once_in_the_same_conversation() -> None:
    client = ScriptedClient(["not json", review_json([finding()])])

    review = request_review(client, ("PROMPT",))

    assert client.messages == ["PROMPT", RETRY_MESSAGE]
    assert len(review.replies) == 2
    assert len(review.result.findings) == 1


def test_the_second_opinion_reads_the_code_without_the_first_argument() -> None:
    """A defence of an argument just read is not a check of it, so it gets a conversation of its own."""
    client = ScriptedClient([review_json([finding()]), review_json([finding()])])

    request_review(client, ("PROMPT",), verify=True)

    assert client.conversations == 2
    second = client.messages[1]
    assert second.startswith("PROMPT")
    assert "Second opinion" in second
    assert "Проблема" in second, "the second reader is told what was found"
    assert "s" in second


def test_a_finding_the_second_opinion_does_not_repeat_is_withdrawn() -> None:
    client = ScriptedClient([review_json([finding()]), review_json([])])

    review = request_review(client, ("PROMPT",), verify=True)

    assert review.result.findings == []
    assert [item.title for item in review.withdrawn] == ["Проблема"]


def test_a_finding_only_the_second_opinion_reports_is_added() -> None:
    """Silence is a claim about the code, so the second reading is asked for one even after it."""
    client = ScriptedClient([review_json([]), review_json([finding(title="Пропущенное")])])

    review = request_review(client, ("PROMPT",), verify=True)

    assert client.conversations == 2
    assert [item.title for item in review.result.findings] == ["Пропущенное"]
    assert [item.title for item in review.added] == ["Пропущенное"]


def test_the_same_defect_reported_at_a_nearby_line_is_one_finding() -> None:
    client = ScriptedClient(
        [review_json([finding(start_line=41, end_line=42)]), review_json([finding(start_line=45, end_line=45)])]
    )

    review = request_review(client, ("PROMPT",), verify=True)

    assert [item.start_line for item in review.result.findings] == [45]
    assert (review.withdrawn, review.added) == ((), ())


def test_the_summary_stays_that_of_the_full_reading() -> None:
    """The second opinion judges findings; the first read the whole change and describes it."""
    client = ScriptedClient(
        [
            json.dumps({"verdict": "comment", "summary": "Полный разбор", "findings": []}),
            json.dumps({"verdict": "approve", "summary": "Коротко", "findings": []}),
        ]
    )

    review = request_review(client, ("PROMPT",), verify=True)

    assert review.result.summary == "Полный разбор"
    assert review.result.verdict is Verdict.COMMENT


@pytest.mark.parametrize(
    "failure",
    [LlmError("the model did not answer in time"), ReviewError("not review JSON", ())],
    ids=["call failed", "answer unusable"],
)
def test_a_failed_re_check_keeps_the_review_it_was_checking(failure: Exception) -> None:
    """The first answer is a complete, paid-for review; the second call failing is not a reason to lose it."""
    client = ScriptedClient([review_json([finding()]), failure])

    review = request_review(client, ("PROMPT",), verify=True)

    assert [item.title for item in review.result.findings] == ["Проблема"]
    assert review.withdrawn == ()


def test_second_invalid_answer_fails_with_both_replies() -> None:
    client = ScriptedClient(["not json", "still not json"])

    with pytest.raises(ReviewError, match="after a retry: invalid JSON") as error:
        request_review(client, ("PROMPT",))

    assert [reply.text for reply in error.value.replies] == ["not json", "still not json"]


@pytest.mark.parametrize(
    ("values", "reason"),
    [
        ({"confidence": 0.5}, "confidence 0.50 is below MIN_CONFIDENCE 0.80"),
        ({"start_line": 44, "end_line": 43}, "end_line is before start_line"),
        ({"file": "img.png"}, "the file is binary"),
    ],
)
def test_findings_are_discarded_with_a_reason(values: dict[str, object], reason: str) -> None:
    kept, discarded = normalize_findings([finding(**values)], FILES, 0.8)

    assert kept == []
    assert [item.reason for item in discarded] == [reason]


@pytest.mark.parametrize(
    "values",
    [
        {"file": "src/Other.kt"},
        {"start_line": 1, "end_line": 5},
        {"start_line": 60, "end_line": 60},
    ],
)
def test_findings_away_from_the_changed_lines_are_kept(values: dict[str, object]) -> None:
    """The review asks the model to follow a change outside the diff; that answer is not thrown away."""
    kept, discarded = normalize_findings([finding(**values)], FILES, 0.8)

    assert [item.id for item in kept] == ["F1"]
    assert discarded == []


@pytest.mark.parametrize(
    "values",
    [
        {},
        {"start_line": 36, "end_line": 37},
        {"start_line": 46, "end_line": 46},
        {"start_line": 1, "end_line": 100},
        {"file": "src/Old.kt", "start_line": 1, "end_line": 1},
        {"confidence": 0.8},
    ],
)
def test_findings_near_changes_are_kept(values: dict[str, object]) -> None:
    kept, discarded = normalize_findings([finding(**values)], FILES, 0.8)

    assert len(kept) == 1
    assert discarded == []


def test_kept_findings_are_sorted_by_severity_and_renumbered() -> None:
    findings = [
        finding(id="A", severity="low", start_line=43, end_line=43),
        finding(id="B", severity="high", start_line=42, end_line=42),
        finding(id="C", severity="low", start_line=40, end_line=40),
    ]

    kept, _ = normalize_findings(findings, FILES, 0.8)

    assert [(item.id, item.severity, item.start_line) for item in kept] == [
        ("F1", Severity.HIGH, 42),
        ("F2", Severity.LOW, 40),
        ("F3", Severity.LOW, 43),
    ]


@pytest.mark.parametrize(
    ("severities", "expected"),
    [
        ([], Verdict.APPROVE),
        (["low", "medium"], Verdict.COMMENT),
        (["low", "high"], Verdict.REQUEST_CHANGES),
        (["blocker"], Verdict.REQUEST_CHANGES),
    ],
)
def test_verdict_follows_kept_findings(severities: list[str], expected: Verdict) -> None:
    assert verdict_for([finding(severity=severity) for severity in severities]) is expected
