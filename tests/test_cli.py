import json
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import ClassVar

import pytest
from typer.testing import CliRunner

from ru.kruasanich.pr_reviewer import cli, pipeline
from ru.kruasanich.pr_reviewer.checks import ChecksReport, GradleTaskResult
from ru.kruasanich.pr_reviewer.comments import InlineComment, PublishedComment, PublishedReview, inline_marker
from ru.kruasanich.pr_reviewer.config import HOME_VARIABLE, ConfigError, Settings
from ru.kruasanich.pr_reviewer.diff import parse_diff
from ru.kruasanich.pr_reviewer.doctor import CheckResult, Status
from ru.kruasanich.pr_reviewer.follow_up import UNANSWERED
from ru.kruasanich.pr_reviewer.github_client import PullRequestNotFoundError
from ru.kruasanich.pr_reviewer.gradle_output import CheckStatus
from ru.kruasanich.pr_reviewer.llm import LlmReply
from ru.kruasanich.pr_reviewer.models import DiffSource, PullRequestInfo, ReviewEvent
from ru.kruasanich.pr_reviewer.pull_requests import LoadedPullRequest
from ru.kruasanich.pr_reviewer.targets import PullRequestTarget
from ru.kruasanich.pr_reviewer.threads import ReviewThread, ThreadComment

runner = CliRunner()

DIFF = "diff --git a/src/A.kt b/src/A.kt\n--- a/src/A.kt\n+++ b/src/A.kt\n@@ -1 +1 @@\n-a\n+b\n"
INFO = PullRequestInfo(
    number=592,
    title="Title",
    body=None,
    url="https://github.com/ventrago/dap-pay/pull/592",
    repository="ventrago/dap-pay",
    author="author",
    base_branch="develop",
    head_branch="feature",
    base_sha="a" * 40,
    head_sha="b" * 40,
    head_repository="ventrago/dap-pay",
    is_cross_repository=False,
    state="OPEN",
    is_draft=False,
    changed_file_count=1,
)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_VARIABLE, str(tmp_path))
    for name in (
        "PR_REVIEWER_ENV_FILE",
        "CURSOR_API_KEY",
        "CURSOR_MODEL",
        "GITHUB_TOKEN",
        "MAX_DIFF_CHARS",
        "MAX_CONTEXT_CHARS",
        "REPOSITORY_PATH",
        "SKILLS_DIR",
        "SKILLS",
        "RUN_LOCAL_CHECKS",
        "CHECK_TASKS",
        "EXPLORE_REPOSITORY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(StubGitCache, "delta", "")
    monkeypatch.setattr(StubGitCache, "rewritten", False)


def stub_doctor(monkeypatch: pytest.MonkeyPatch, results: list[CheckResult]) -> None:
    class StubDoctor:
        def __init__(self, settings: Settings) -> None:
            self.settings = settings

        def run_checks(self) -> list[CheckResult]:
            return results

    monkeypatch.setattr(cli, "Doctor", StubDoctor)


def test_help_lists_doctor() -> None:
    result = runner.invoke(cli.app, ["--help"])

    assert result.exit_code == 0
    assert "doctor" in result.output


def test_doctor_prints_results_and_succeeds_with_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_doctor(
        monkeypatch,
        [CheckResult("python", Status.OK, "3.12"), CheckResult(".env", Status.WARN, "not found")],
    )

    result = runner.invoke(cli.app, ["doctor"])

    assert result.exit_code == 0
    assert "[OK  ] python: 3.12" in result.output
    assert "[WARN] .env: not found" in result.output


def test_doctor_fails_when_a_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_doctor(monkeypatch, [CheckResult("cursor api key", Status.FAIL, "CURSOR_API_KEY is not set")])

    result = runner.invoke(cli.app, ["doctor"])

    assert result.exit_code == 1
    assert "[FAIL] cursor api key: CURSOR_API_KEY is not set" in result.output


def stub_loader(monkeypatch: pytest.MonkeyPatch, diff: str, **info_changes: object) -> None:
    info = INFO.model_copy(update=info_changes)

    class StubLoader:
        git_cache = StubGitCache()

        @classmethod
        def create(cls, _: Settings) -> "StubLoader":
            return cls()

        def load(self, target: PullRequestTarget) -> LoadedPullRequest:
            files = tuple(parse_diff(diff))
            return LoadedPullRequest(
                info.model_copy(update={"changed_files": [file_diff.file.path for file_diff in files]}),
                diff,
                files,
                DiffSource.GITHUB,
            )

    monkeypatch.setattr(cli, "PullRequestLoader", StubLoader)


class StubGitCache:
    delta: ClassVar[str] = ""
    """The diff of the commits pushed after the saved review, used by `recheck`."""
    rewritten: ClassVar[bool] = False
    """Whether the branch was rebased or amended since the saved review."""

    @contextmanager
    def worktree(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> Iterator[Path]:
        with tempfile.TemporaryDirectory(prefix="stub-worktree-") as directory:
            yield Path(directory)

    def read_files(self, target: PullRequestTarget, base_sha: str, head_sha: str, paths: list[str]) -> dict[str, str]:
        return {path: "class A\n" for path in paths if path == "src/A.kt"}

    def diff(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> str:
        return StubGitCache.delta

    def changes_between(self, target: PullRequestTarget, old_sha: str, new_sha: str) -> str:
        return StubGitCache.delta

    def builds_on(self, target: PullRequestTarget, old_sha: str, new_sha: str) -> bool:
        return not StubGitCache.rewritten


def test_context_saves_metadata_and_diff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(cli.app, ["context", "https://github.com/ventrago/dap-pay/pull/592"])

    assert result.exit_code == 0, result.output
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    assert (directory / "diff.patch").read_text(encoding="utf-8") == DIFF
    metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["pull_request"]["changed_files"] == ["src/A.kt"]
    assert metadata["diff_source"] == "github"
    context_text = (directory / "context.txt").read_text(encoding="utf-8")
    assert "--- FILE: src/A.kt ---\nclass A\n--- END FILE ---" in context_text
    assert (directory / "validation.txt").exists()
    assert "Pull request  ventrago/dap-pay#592 (open)" in result.output
    assert "1 full files, 0 omitted, 0 excluded" in result.output
    assert "Files         1: 1 modified; 0 binary" in result.output
    assert "Warning" not in result.output


def test_context_warns_about_truncation_fork_and_file_count(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_DIFF_CHARS", "10")
    stub_loader(monkeypatch, DIFF, is_cross_repository=True, head_repository="someone/dap-pay", changed_file_count=3)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert "Warning: the pull request comes from the fork someone/dap-pay" in result.output
    assert "Warning: GitHub reports 3 changed files, the diff contains 1" in result.output
    assert (
        "Warning: the diff was shortened to fit MAX_DIFF_CHARS (1 files omitted, 0 partially): src/A.kt"
        in result.output
    )


def write_skills(directory: Path, *names: str) -> Path:
    for name in names:
        (directory / name).mkdir(parents=True)
        (directory / name / "SKILL.md").write_text(f"---\nname: {name}\n---\n# {name}\n", encoding="utf-8")
    return directory


def test_context_options_override_limits_and_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_DIFF_CHARS", "10")
    skills_dir = write_skills(tmp_path / "skills", "kotlin-clean-code", "pr-review", "github-pr-description")
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(
        cli.app,
        [
            "context",
            "592",
            "--repo",
            "ventrago/dap-pay",
            "--max-diff-chars",
            "500000",
            "--max-context-chars",
            "900000",
            "--skills-dir",
            str(skills_dir),
            "--skill",
            "pr-review",
            "--skill",
            "kotlin-clean-code",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "Skills        2: pr-review, kotlin-clean-code (32 chars)" in result.output
    assert "Limits        diff 500000 chars, context 900000 chars" in result.output
    assert "MAX_DIFF_CHARS" not in result.output


def test_context_uses_every_skill_from_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SKILLS_DIR", str(write_skills(tmp_path / "skills", "b-skill", "a-skill")))
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay"])

    assert "Skills        2: a-skill, b-skill" in result.output


def test_context_without_skills_directory_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay"])

    assert "Skills        none (SKILLS_DIR is not set)" in result.output


def test_context_fails_on_unknown_skill_before_calling_github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class UnexpectedLoader:
        @classmethod
        def create(cls, _: Settings) -> "UnexpectedLoader":
            return cls()

        def load(self, target: PullRequestTarget) -> LoadedPullRequest:
            raise AssertionError("GitHub must not be called")

    monkeypatch.setattr(cli, "PullRequestLoader", UnexpectedLoader)
    skills_dir = write_skills(tmp_path / "skills", "pr-review")

    result = runner.invoke(
        cli.app, ["context", "592", "--repo", "o/r", "--skills-dir", str(skills_dir), "--skill", "nope"]
    )

    assert result.exit_code == 1
    assert "Error: Skills not found" in result.output


def test_invalid_limit_option_is_rejected() -> None:
    result = runner.invoke(cli.app, ["context", "592", "--repo", "o/r", "--max-diff-chars", "0"])

    assert result.exit_code == 2


def test_context_reports_empty_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    stub_loader(monkeypatch, "", changed_file_count=0)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert "Warning: the diff is empty; there is nothing to review" in result.output


def test_context_fails_on_github_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FailingLoader:
        @classmethod
        def create(cls, _: Settings) -> "FailingLoader":
            return cls()

        def load(self, target: PullRequestTarget) -> LoadedPullRequest:
            raise PullRequestNotFoundError(f"Pull request {target} does not exist")

    monkeypatch.setattr(cli, "PullRequestLoader", FailingLoader)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "Error: Pull request ventrago/dap-pay#592 does not exist" in result.output


def test_context_rejects_invalid_reference() -> None:
    result = runner.invoke(cli.app, ["context", "not-a-pr", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "Error: Expected a pull request number or a URL" in result.output


class FakeLlmClient:
    label = "fake-model"
    answers: ClassVar[list[str]] = []
    prompts: ClassVar[list[str]] = []
    workspaces: ClassVar[list[Path | None]] = []
    """The directory the model was allowed to read in each conversation."""

    @classmethod
    def from_settings(cls, settings: Settings) -> "FakeLlmClient":
        if settings.cursor_api_key is None:
            raise ConfigError("CURSOR_API_KEY and CURSOR_MODEL must be set; run `pr-reviewer doctor`")
        return cls()

    @contextmanager
    def conversation(self, workspace: Path | None = None) -> Iterator["FakeLlmClient"]:
        FakeLlmClient.workspaces.append(workspace)
        yield self

    def send(self, message: str) -> LlmReply:
        FakeLlmClient.prompts.append(message)
        # The last answer is repeated: the re-check of the findings confirms them unchanged.
        answer = FakeLlmClient.answers.pop(0) if len(FakeLlmClient.answers) > 1 else FakeLlmClient.answers[0]
        return LlmReply(answer, input_tokens=5000, output_tokens=700, duration_ms=65_000)


def answer(*findings: dict[str, object], verdict: str = "comment") -> str:
    return json.dumps({"verdict": verdict, "summary": "Есть замечание", "findings": list(findings)})


FINDING = {
    "id": "F9",
    "severity": "high",
    "confidence": 0.9,
    "file": "src/A.kt",
    "start_line": 1,
    "end_line": 1,
    "title": "Потеря данных",
    "problem": "p",
    "scenario": "s",
    "recommendation": "r",
    "rule_id": "kotlin-clean-code",
}


@pytest.fixture
def fake_llm(monkeypatch: pytest.MonkeyPatch) -> type[FakeLlmClient]:
    monkeypatch.setenv("CURSOR_API_KEY", "key")
    monkeypatch.setenv("CURSOR_MODEL", "fake-model")
    FakeLlmClient.answers = []
    FakeLlmClient.prompts = []
    FakeLlmClient.workspaces = []
    monkeypatch.setattr(cli, "client_from_settings", FakeLlmClient.from_settings)
    return FakeLlmClient


def test_review_saves_reports_and_prints_findings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    stub_loader(monkeypatch, DIFF)
    model_answer = answer(FINDING, {**FINDING, "id": "F2", "confidence": 0.3}, verdict="comment")
    fake_llm.answers = [model_answer]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    report = json.loads((directory / "review.json").read_text(encoding="utf-8"))
    assert report["verdict"] == "request_changes"
    assert report["model_verdict"] == "comment"
    assert [finding["id"] for finding in report["findings"]] == ["F1"]
    assert report["discarded"][0]["reason"] == "confidence 0.30 is below MIN_CONFIDENCE 0.50"
    # REVIEW_LANGUAGE defaults to Russian, so the report headings are Russian too.
    assert "# Ревью ventrago/dap-pay#592" in (directory / "review.md").read_text(encoding="utf-8")
    raw = (directory / "raw-response.txt").read_text(encoding="utf-8")
    assert raw.startswith("----- answer 1 -----")
    assert raw.count(model_answer) == 2
    assert "--- FILE: src/A.kt ---" in fake_llm.prompts[0]
    assert "Verdict       request_changes (model: comment)" in result.output
    assert "Findings      1 (1 high); 1 discarded" in result.output
    assert "  F1 [high] src/A.kt:1  Потеря данных" in result.output
    # The re-check of the findings is a second call, so time and tokens are the sum of both.
    assert "Model         fake-model, 130s, 10000 input / 1400 output tokens" in result.output


def test_findings_withdrawn_on_the_re_check_become_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING), answer(verdict="approve")]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    report = json.loads((tmp_path / "reports/ventrago/dap-pay/pr-592/review.json").read_text(encoding="utf-8"))
    assert report["findings"] == []
    assert report["verdict"] == "approve"
    assert report["discarded"][0]["reason"] == "the second opinion could not defend it from the code"
    assert len(fake_llm.prompts) == 2


def test_no_verify_asks_the_model_once(monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--no-verify"])

    assert result.exit_code == 0, result.output
    assert len(fake_llm.prompts) == 1


def test_review_retries_invalid_json_and_fails_after_second_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = ["not json", "still not json"]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "did not return a valid review after a retry" in result.output
    raw = (tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592" / "raw-response.txt").read_text(encoding="utf-8")
    assert raw == "----- answer 1 -----\n\nnot json\n\n----- answer 2 -----\n\nstill not json"
    assert not (tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592" / "review.json").exists()


def test_review_without_cursor_settings_fails_before_github(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "client_from_settings", FakeLlmClient.from_settings)
    monkeypatch.setattr(cli, "PullRequestLoader", None)

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 2
    assert "run `pr-reviewer doctor`" in result.output


def test_review_of_empty_diff_does_not_call_the_model(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    stub_loader(monkeypatch, "", changed_file_count=0)

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert "Nothing to review: the diff is empty." in result.output
    assert fake_llm.prompts == []


class StubGradleChecks:
    runs: ClassVar[int] = 0

    def __init__(self, settings: Settings, cache: object) -> None:
        self.tasks = settings.check_tasks

    def run_checks(self, target: PullRequestTarget, base_sha: str, head_sha: str) -> ChecksReport:
        StubGradleChecks.runs += 1
        results = (
            GradleTaskResult("check", CheckStatus.FAILED, "exit code 1", "gradle-check.txt", "e: A.kt:1:1 Unresolved"),
            GradleTaskResult("detekt", CheckStatus.ENVIRONMENT_FAILURE, "dependency resolution", "detekt.txt"),
        )
        return ChecksReport(results, {"gradle-check.txt": "full log\n", "detekt.txt": "Could not resolve\n"})


@pytest.fixture
def stub_checks(monkeypatch: pytest.MonkeyPatch) -> type[StubGradleChecks]:
    StubGradleChecks.runs = 0
    monkeypatch.setattr(pipeline, "GradleChecks", StubGradleChecks)
    return StubGradleChecks


def test_checks_results_go_to_reports_and_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stub_checks: type[StubGradleChecks]
) -> None:
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay", "--run-checks"])

    assert result.exit_code == 0, result.output
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    prompt = (directory / "context.txt").read_text(encoding="utf-8")
    assert "- check: failed. Output excerpt:\n\n```text\ne: A.kt:1:1 Unresolved\n```" in prompt
    assert "- detekt: could not run (dependency resolution); this says nothing about the code." in prompt
    assert (directory / "gradle-check.txt").read_text(encoding="utf-8") == "full log\n"
    assert "- check: failed (exit code 1); log: gradle-check.txt" in (directory / "validation.txt").read_text(
        encoding="utf-8"
    )
    assert "Checks        check failed, detekt environment_failure" in result.output
    assert "Warning: detekt could not run (dependency resolution); see detekt.txt" in result.output


def test_checks_of_a_fork_need_confirmation(
    monkeypatch: pytest.MonkeyPatch, stub_checks: type[StubGradleChecks]
) -> None:
    stub_loader(monkeypatch, DIFF, is_cross_repository=True, head_repository="someone/dap-pay")

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay", "--run-checks"])

    assert result.exit_code == 0, result.output
    assert stub_checks.runs == 0
    assert "Pass --yes to confirm in a non-interactive run." in result.output
    assert "Warning: local checks were skipped because they were not confirmed" in result.output


def test_checks_of_a_fork_run_with_yes(monkeypatch: pytest.MonkeyPatch, stub_checks: type[StubGradleChecks]) -> None:
    stub_loader(monkeypatch, DIFF, is_cross_repository=True, head_repository="someone/dap-pay")

    result = runner.invoke(cli.app, ["context", "592", "--repo", "ventrago/dap-pay", "--run-checks", "--yes"])

    assert result.exit_code == 0, result.output
    assert stub_checks.runs == 1


class StubPublisher:
    published: ClassVar[list[tuple[str, str]]] = []
    reviews: ClassVar[list[tuple[str, list[InlineComment]]]] = []
    events: ClassVar[list[ReviewEvent]] = []
    markers: ClassVar[set[str]] = set()
    updated = False

    def __init__(self, settings: Settings, *_: object) -> None:
        self.settings = settings

    def publish(self, target: PullRequestTarget, body: str) -> PublishedComment:
        StubPublisher.published.append((str(target), body))
        url = f"https://github.com/{target.repository}/pull/{target.number}#issuecomment-1"
        return PublishedComment(url, updated=StubPublisher.updated)

    def publish_review(
        self,
        target: PullRequestTarget,
        head_sha: str,
        body: str,
        comments: Sequence[InlineComment],
        event: ReviewEvent = ReviewEvent.COMMENT,
    ) -> PublishedReview:
        StubPublisher.reviews.append((body, list(comments)))
        StubPublisher.events.append(event)
        url = f"https://github.com/{target.repository}/pull/{target.number}#pullrequestreview-1"
        return PublishedReview(url, len(comments), event)

    def published_inline_markers(self, target: PullRequestTarget) -> set[str]:
        return StubPublisher.markers


@pytest.fixture
def stub_publisher(monkeypatch: pytest.MonkeyPatch) -> type[StubPublisher]:
    StubPublisher.published = []
    StubPublisher.reviews = []
    StubPublisher.events = []
    StubPublisher.markers = set()
    StubPublisher.updated = False
    monkeypatch.setattr(pipeline, "CommentPublisher", StubPublisher)
    return StubPublisher


def test_comment_is_shown_and_published_with_yes(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-comment", "--yes"])

    assert result.exit_code == 0, result.output
    assert "The following comment will be published to GitHub:" in result.output
    assert "<!-- pr-reviewer: ventrago/dap-pay#592 -->" in result.output
    assert "## Ревью от pr-reviewer: request_changes" in result.output
    target, body = stub_publisher.published[0]
    assert target == "ventrago/dap-pay#592"
    assert body.startswith("<!-- pr-reviewer: ventrago/dap-pay#592 -->")
    assert "Потеря данных" in body
    assert "Published: https://github.com/ventrago/dap-pay/pull/592#issuecomment-1" in result.output


def test_updating_an_earlier_comment_is_reported(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]
    stub_publisher.updated = True

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-comment", "--yes"])

    assert "Updated: https://github.com/ventrago/dap-pay/pull/592#issuecomment-1" in result.output


def test_nothing_is_published_without_confirmation(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-comment"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.published == []
    assert "Pass --yes to confirm in a non-interactive run." in result.output
    assert "Nothing was published." in result.output


def test_review_without_the_flag_publishes_nothing(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.published == []
    assert "will be published" not in result.output


def test_missing_env_file_option_is_a_configuration_error(tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["--env-file", str(tmp_path / "missing.env"), "doctor"])

    assert result.exit_code == 2
    assert "Configuration error: Environment file not found" in result.output


def test_publish_sends_the_saved_review_without_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]
    runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])
    FakeLlmClient.prompts = []

    result = runner.invoke(cli.app, ["publish", "592", "--repo", "ventrago/dap-pay", "--yes"])

    assert result.exit_code == 0, result.output
    assert fake_llm.prompts == []
    target, body = stub_publisher.published[0]
    assert (target, body.startswith("<!-- pr-reviewer: ventrago/dap-pay#592 -->")) == ("ventrago/dap-pay#592", True)


NEW_COMMITS_DIFF = (
    "diff --git a/src/A.kt b/src/A.kt\n--- a/src/A.kt\n+++ b/src/A.kt\n@@ -1 +1,2 @@\n b\n+val guard = true\n"
)


def save_review(directory: Path, head_sha: str, *findings: dict[str, object]) -> None:
    """A review of an earlier run, the input of `recheck`."""
    report = {
        "repository": "ventrago/dap-pay",
        "number": 592,
        "url": "https://github.com/ventrago/dap-pay/pull/592",
        "head_sha": head_sha,
        "model": "fake-model",
        "generated_at": "2026-09-15T17:30:00Z",
        "verdict": "request_changes",
        "model_verdict": "request_changes",
        "summary": "Есть замечание",
        "findings": [{**FINDING, "id": f"F{index}"} for index, _ in enumerate(findings, start=1)],
        "discarded": [],
        "coverage_warnings": [],
        "tokens": None,
        "duration_seconds": 1.0,
    }
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "review.json").write_text(json.dumps(report), encoding="utf-8")


def save_cases(home: Path, *marked: dict[str, object]) -> None:
    case = {"url": "https://github.com/ventrago/dap-pay/pull/592", "head_sha": "a" * 40, "marked": list(marked)}
    payload = {"cases": [case]}
    (home / "cases.json").write_text(json.dumps(payload), encoding="utf-8")


def test_eval_scores_the_saved_review_against_the_known_defects(tmp_path: Path) -> None:
    save_review(tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592", "a" * 40, FINDING)
    save_cases(
        tmp_path,
        {"id": "E1", "mark": "defect", "summary": "Потеря данных", "file": "src/A.kt", "start_line": 1},
        {"id": "E2", "mark": "defect", "summary": "Нет индекса", "file": "src/B.kt", "start_line": 10},
    )

    result = runner.invoke(cli.app, ["eval"])

    assert result.exit_code == 0, result.output
    assert "found   E1 src/A.kt:1  Потеря данных" in result.output
    assert "missed  E2 src/B.kt:10  Нет индекса" in result.output
    assert "1/2 known defects found (50%)" in result.output


def test_eval_without_a_case_file_says_where_it_is_expected(tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["eval"])

    assert result.exit_code == 1
    assert "No evaluation cases" in result.output


def follow_up_answer(*revisions: dict[str, object], new_findings: list[dict[str, object]] | None = None) -> str:
    return json.dumps(
        {"summary": "Одно закрыто, одно нет", "revisions": list(revisions), "new_findings": new_findings or []}
    )


def test_recheck_states_every_earlier_finding_and_saves_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING, FINDING)
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    fake_llm.answers = [
        follow_up_answer(
            {"id": "F1", "state": "fixed", "evidence": "строка 2 добавляет guard"},
            {"id": "F2", "state": "open", "evidence": "код не тронут"},
        )
    ]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert "Revisions     aaaaaaaaaaaa..bbbbbbbbbbbb" in result.output
    assert "F1 [fixed]" in result.output
    assert "F2 [open]" in result.output
    saved = json.loads((directory / "follow-up.json").read_text(encoding="utf-8"))
    assert [item["state"] for item in saved["checked"]] == ["fixed", "open"]
    assert "исправлено" in (directory / "follow-up.md").read_text(encoding="utf-8")
    # The re-check judges the code at the new head, so it must be told how it may reach that code.
    assert "# The repository" in (directory / "follow-up-context.txt").read_text(encoding="utf-8")


def test_a_rewritten_branch_is_named_to_the_user_and_to_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    """After a rebase the diff also carries the base branch, and neither side may read it as new work."""
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    stub_loader(monkeypatch, DIFF)
    monkeypatch.setattr(StubGitCache, "delta", NEW_COMMITS_DIFF)
    monkeypatch.setattr(StubGitCache, "rewritten", True)
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "закрыто"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert "The branch was rewritten since aaaaaaaaaaaa" in result.output
    assert "what the rebase brought in" in (directory / "follow-up-context.txt").read_text(encoding="utf-8")


def test_a_finding_the_recheck_says_nothing_about_stays_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING, FINDING)
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "закрыто"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    saved = json.loads((directory / "follow-up.json").read_text(encoding="utf-8"))
    assert [item["state"] for item in saved["checked"]] == ["fixed", "open"]
    assert saved["checked"][1]["evidence"] == UNANSWERED


def test_recheck_of_an_unchanged_branch_reports_that_there_is_nothing_to_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    save_review(tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592", "b" * 40, FINDING)
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [follow_up_answer()]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "there are no new commits to check" in result.output
    assert fake_llm.prompts == []


class StubThreadClient:
    threads_of: ClassVar[list[ReviewThread]] = []
    replies: ClassVar[list[tuple[str, str]]] = []
    resolved: ClassVar[list[str]] = []

    def __init__(self, settings: Settings, *_: object) -> None:
        self.settings = settings

    def threads(self, target: PullRequestTarget) -> tuple[ReviewThread, ...]:
        return tuple(StubThreadClient.threads_of)

    def reply(self, target: PullRequestTarget, thread_id: str, body: str) -> None:
        StubThreadClient.replies.append((thread_id, body))

    def resolve(self, target: PullRequestTarget, thread_id: str) -> None:
        StubThreadClient.resolved.append(thread_id)


@pytest.fixture
def stub_threads(monkeypatch: pytest.MonkeyPatch) -> type[StubThreadClient]:
    StubThreadClient.threads_of = []
    StubThreadClient.replies = []
    StubThreadClient.resolved = []
    monkeypatch.setattr(pipeline, "ThreadClient", StubThreadClient)
    return StubThreadClient


def own_thread(
    identifier: str, head_sha: str, line: int = 1, resolved: bool = False, answered: bool = False
) -> ReviewThread:
    marker = inline_marker(PullRequestTarget("ventrago/dap-pay", 592), head_sha, "src/A.kt", line)
    comments = (ThreadComment("Kruasanich", f"{marker}\n**[high] Потеря данных**"),)
    if answered:
        comments += (ThreadComment("subbbotin", "Так задумано, объясняю почему"),)
    return ReviewThread(identifier, resolved, False, "src/A.kt", line, comments, answered)


def test_publishing_a_follow_up_answers_and_resolves_the_thread_of_a_fixed_finding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: type[FakeLlmClient],
    stub_publisher: type[StubPublisher],
    stub_threads: type[StubThreadClient],
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    (directory / "diff.patch").write_text(DIFF, encoding="utf-8")
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    stub_threads.threads_of = [own_thread("T1", "a" * 40)]
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "строка 2 добавляет guard"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay", "--publish", "--yes"])

    assert result.exit_code == 0, result.output
    assert stub_threads.resolved == ["T1"]
    thread_id, body = stub_threads.replies[0]
    assert (thread_id, body) == ("T1", "Закрыто в `bbbbbbbbbbbb`: строка 2 добавляет guard")
    review_body, comments = stub_publisher.reviews[0]
    assert comments == []
    assert "Закрыто новыми коммитами (1)" in review_body
    assert "Threads       1 answered and resolved" in result.output


def test_a_thread_somebody_replied_in_is_answered_but_left_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: type[FakeLlmClient],
    stub_publisher: type[StubPublisher],
    stub_threads: type[StubThreadClient],
) -> None:
    """Resolving would close a conversation this tool is only one side of."""
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    (directory / "diff.patch").write_text(DIFF, encoding="utf-8")
    stub_loader(monkeypatch, DIFF)
    monkeypatch.setattr(StubGitCache, "delta", NEW_COMMITS_DIFF)
    stub_threads.threads_of = [own_thread("T1", "a" * 40, answered=True)]
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "закрыто"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay", "--publish", "--yes"])

    assert result.exit_code == 0, result.output
    assert [thread for thread, _ in stub_threads.replies] == ["T1"]
    assert stub_threads.resolved == []
    assert "1 answered but not resolved: somebody replied in the thread" in result.output


def test_a_thread_resolved_before_the_run_is_left_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: type[FakeLlmClient],
    stub_publisher: type[StubPublisher],
    stub_threads: type[StubThreadClient],
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    (directory / "diff.patch").write_text(DIFF, encoding="utf-8")
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    stub_threads.threads_of = [own_thread("T1", "a" * 40, resolved=True)]
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "закрыто"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay", "--publish", "--yes"])

    assert result.exit_code == 0, result.output
    assert (stub_threads.replies, stub_threads.resolved) == ([], [])
    assert "1 threads were resolved before this run" in result.output


def test_an_open_finding_keeps_its_thread_and_lands_in_the_follow_up_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: type[FakeLlmClient],
    stub_publisher: type[StubPublisher],
    stub_threads: type[StubThreadClient],
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    (directory / "diff.patch").write_text(DIFF, encoding="utf-8")
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    stub_threads.threads_of = [own_thread("T1", "a" * 40)]
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "open", "evidence": "код не тронут"})]

    result = runner.invoke(
        cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay", "--publish", "--event", "auto", "--yes"]
    )

    assert result.exit_code == 0, result.output
    assert (stub_threads.replies, stub_threads.resolved) == ([], [])
    review_body, _ = stub_publisher.reviews[0]
    assert "Остаётся открытым (1)" in review_body
    # A high finding that is still open keeps the merge blocked.
    assert stub_publisher.events == [ReviewEvent.REQUEST_CHANGES]


def test_nothing_is_published_by_a_recheck_without_the_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_llm: type[FakeLlmClient],
    stub_publisher: type[StubPublisher],
    stub_threads: type[StubThreadClient],
) -> None:
    directory = tmp_path / "reports" / "ventrago" / "dap-pay" / "pr-592"
    save_review(directory, "a" * 40, FINDING)
    (directory / "diff.patch").write_text(DIFF, encoding="utf-8")
    stub_loader(monkeypatch, DIFF)
    StubGitCache.delta = NEW_COMMITS_DIFF
    stub_threads.threads_of = [own_thread("T1", "a" * 40)]
    fake_llm.answers = [follow_up_answer({"id": "F1", "state": "fixed", "evidence": "закрыто"})]

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay", "--yes"])

    assert result.exit_code == 0, result.output
    assert (stub_threads.replies, stub_threads.resolved, stub_publisher.reviews) == ([], [], [])


def test_recheck_without_a_saved_review_fails(monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]) -> None:
    stub_loader(monkeypatch, DIFF)

    result = runner.invoke(cli.app, ["recheck", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "No saved review in" in result.output


def test_publish_without_a_saved_review_fails(
    monkeypatch: pytest.MonkeyPatch, stub_publisher: type[StubPublisher]
) -> None:
    result = runner.invoke(cli.app, ["publish", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 1
    assert "No saved review in" in result.output
    assert stub_publisher.published == []


def test_findings_are_published_on_their_lines(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--yes"])

    assert result.exit_code == 0, result.output
    body, comments = stub_publisher.reviews[0]
    assert [(comment.path, comment.line) for comment in comments] == [("src/A.kt", 1)]
    assert comments[0].body.startswith(
        inline_marker(PullRequestTarget("ventrago/dap-pay", 592), "b" * 40, "src/A.kt", 1)
    )
    assert "**[high] Потеря данных**" in comments[0].body
    assert body.startswith("<!-- pr-reviewer: ventrago/dap-pay#592 -->")
    assert "Inline        1 on lines" in result.output
    assert "#pullrequestreview-1" in result.output


def test_the_event_option_reaches_the_review_and_the_question(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    command = ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--event", "request-changes"]
    result = runner.invoke(cli.app, [*command, "--yes"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.events == [ReviewEvent.REQUEST_CHANGES]
    assert "Event         REQUEST_CHANGES" in result.output


def test_the_question_names_what_the_event_does(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    """Requesting changes blocks the merge and overrides earlier approvals; the question says so."""
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    command = ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--event", "request-changes"]
    result = runner.invoke(cli.app, command)

    assert result.exit_code == 0, result.output
    assert "requesting changes, which blocks the merge" in result.output
    assert stub_publisher.events == []


def test_auto_takes_the_event_from_the_verdict(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING, verdict="request_changes")]

    command = ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--event", "auto", "--yes"]
    result = runner.invoke(cli.app, command)

    assert result.exit_code == 0, result.output
    assert stub_publisher.events == [ReviewEvent.REQUEST_CHANGES]


def test_the_model_is_given_the_head_worktree_to_read(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    assert fake_llm.workspaces[0] is not None
    assert "reading the repository at bbbbbbbbbbbb" in result.output
    assert "The working directory is the repository at the head commit" in fake_llm.prompts[0]


def test_exploration_can_be_turned_off(monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient]) -> None:
    monkeypatch.setenv("EXPLORE_REPOSITORY", "false")
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])

    assert result.exit_code == 0, result.output
    # Two conversations: the review and the second opinion, neither given a worktree.
    assert set(fake_llm.workspaces) == {None}
    assert "reading the repository" not in result.output
    assert "The working directory is the repository" not in fake_llm.prompts[0]


def test_a_second_run_does_not_repeat_the_same_line_comments(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]
    stub_publisher.markers = {inline_marker(PullRequestTarget("ventrago/dap-pay", 592), "b" * 40, "src/A.kt", 1)}

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--yes"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.reviews == []
    assert "Every finding is already published on its line" in result.output


DELETED_FILE_DIFF = (
    DIFF + "diff --git a/src/Old.kt b/src/Old.kt\ndeleted file mode 100644\n"
    "--- a/src/Old.kt\n+++ /dev/null\n@@ -1,2 +0,0 @@\n-class Old\n-\n"
)


def test_a_finding_without_a_line_in_the_diff_stays_in_the_review_text(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DELETED_FILE_DIFF, changed_file_count=2)
    fake_llm.answers = [answer({**FINDING, "file": "src/Old.kt"})]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--yes"])

    assert result.exit_code == 0, result.output
    assert "1 without a line in the diff" in result.output
    body, comments = stub_publisher.reviews[0]
    assert comments == []
    assert "`src/Old.kt:1` Потеря данных" in body


def test_publish_inline_uses_the_saved_review_and_diff(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]
    runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay"])
    FakeLlmClient.prompts = []

    result = runner.invoke(cli.app, ["publish", "592", "--repo", "ventrago/dap-pay", "--inline", "--yes"])

    assert result.exit_code == 0, result.output
    assert fake_llm.prompts == []
    _, comments = stub_publisher.reviews[0]
    assert [(comment.path, comment.line) for comment in comments] == [("src/A.kt", 1)]


def test_nothing_is_published_on_lines_without_confirmation(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(FINDING)]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.reviews == []
    assert "Nothing was published." in result.output


def test_a_review_without_findings_publishes_nothing_on_lines(
    monkeypatch: pytest.MonkeyPatch, fake_llm: type[FakeLlmClient], stub_publisher: type[StubPublisher]
) -> None:
    stub_loader(monkeypatch, DIFF)
    fake_llm.answers = [answer(verdict="approve")]

    result = runner.invoke(cli.app, ["review", "592", "--repo", "ventrago/dap-pay", "--publish-inline", "--yes"])

    assert result.exit_code == 0, result.output
    assert stub_publisher.reviews == []
    assert "There are no findings to publish on lines." in result.output
