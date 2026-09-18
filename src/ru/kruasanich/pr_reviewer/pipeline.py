"""The review workflow: collect the pull request, run checks, build the context, ask the model, save reports."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .anchors import anchor_of
from .checks import ChecksReport, GradleChecks
from .comments import CommentPublisher, InlineComment, PublishedComment, PublishedReview, inline_marker
from .config import Settings
from .context_builder import ReviewContext, Surroundings, build_contexts
from .diff import FileDiff, parse_diff
from .evaluation import EvalSummary, load_cases, score
from .file_selection import collect_files
from .follow_up import (
    NewCommits,
    UnchangedBranchError,
    build_follow_up_context,
    build_follow_up_report,
    request_follow_up,
)
from .github_client import GitHubError
from .llm import LlmClient, LlmReply
from .models import CheckedFinding, DiffSource, Finding, FindingState, FollowUpReport, ReviewEvent, ReviewReport
from .process import run_command
from .pull_requests import LoadedPullRequest, PullRequestLoader
from .report import (
    DEFAULT_LANGUAGE,
    MissingReportError,
    checks_summary,
    labels,
    load_diff,
    load_report,
    render_follow_up_markdown,
    render_follow_up_review_body,
    render_inline_comment,
    render_markdown,
    render_review_body,
    render_thread_reply,
    report_directory,
    write_report_file,
)
from .reviewer import ReviewError, build_report, request_review
from .skills import Skill, load_skills
from .targets import PullRequestTarget, linked_pull_requests, resolve_target
from .threads import ReviewThread, ThreadClient

type Confirm = Callable[[str], bool]
type Notify = Callable[[str], None]


@dataclass(frozen=True)
class PreparedReview:
    target: PullRequestTarget
    loaded: LoadedPullRequest
    skills: tuple[Skill, ...]
    checks: ChecksReport | None
    contexts: tuple[ReviewContext, ...]
    """One prompt, or several when the change is too large to send at once; empty for an empty diff."""
    saved: tuple[Path, ...]

    @property
    def warnings(self) -> list[str]:
        info = self.loaded.info
        conditions = [
            (info.state != "OPEN", f"the pull request is {info.state.lower()}"),
            (info.is_cross_repository, f"the pull request comes from the fork {info.head_repository}"),
            (not self.loaded.files, "the diff is empty; there is nothing to review"),
            (self.loaded.diff_source is DiffSource.GIT, "the diff is too large for the GitHub API; built with git"),
            (
                len(self.loaded.files) != info.changed_file_count,
                f"GitHub reports {info.changed_file_count} changed files, the diff contains {len(self.loaded.files)}",
            ),
        ]
        warnings = [message for applies, message in conditions if applies]
        # The terminal speaks English; the report follows REVIEW_LANGUAGE.
        warnings += [
            warning.render(labels(DEFAULT_LANGUAGE)) for context in self.contexts for warning in context.warnings
        ]
        if self.checks is not None:
            warnings += [
                f"{result.task} could not run ({result.reason}); see {result.log_file}"
                for result in self.checks.environment_failures
            ]
        return warnings


@dataclass(frozen=True)
class InlinePublication:
    """What happened to the findings when the review was published on the lines."""

    review: PublishedReview | None
    posted: tuple[Finding, ...]
    skipped: tuple[Finding, ...]
    """Already published for this revision by an earlier run."""
    unanchored: tuple[Finding, ...]
    """The diff shows no line of these; they stay in the text of the review."""


@dataclass(frozen=True)
class ReviewOutcome:
    report: ReviewReport
    saved: tuple[Path, ...]


@dataclass(frozen=True)
class _PreparedComments:
    comments: list[InlineComment]
    posted: tuple[Finding, ...]
    skipped: tuple[Finding, ...]
    """Already published for this revision by an earlier run."""
    unanchored: tuple[Finding, ...]


@dataclass(frozen=True)
class FollowUpPublication:
    """What the follow-up round did to the threads of the earlier review."""

    review: PublishedReview
    closed: tuple[CheckedFinding, ...]
    """Answered and resolved by this run."""
    already_resolved: tuple[CheckedFinding, ...]
    unmatched: tuple[CheckedFinding, ...]
    """Fixed, but no thread of this tool holds them: the earlier review was not published on lines."""
    new_comments: tuple[Finding, ...]
    discussed: tuple[CheckedFinding, ...] = ()
    """Answered, but left open: somebody is talking in the thread and decides when it is over."""


@dataclass(frozen=True)
class FollowUpOutcome:
    report: FollowUpReport
    saved: tuple[Path, ...]
    new_commits: tuple[FileDiff, ...]
    """The diff the re-check was made against; the new findings are anchored in it."""


@dataclass(frozen=True)
class ReviewPipeline:
    settings: Settings
    loader: PullRequestLoader
    confirm: Confirm
    """Asks the user a yes/no question; used before running build scripts from a fork."""
    notify: Notify

    def resolve(self, reference: str, repository: str | None) -> PullRequestTarget:
        return resolve_target(reference, repository, self.settings, run_command)

    def prepare(self, target: PullRequestTarget, paired: Sequence[PullRequestTarget] = ()) -> PreparedReview:
        skills = self._skills()
        loaded = self.loader.load(target)
        checks = self._checks(target, loaded) if loaded.files and self.settings.run_local_checks else None
        surroundings = Surroundings(checks, self._open_threads(target), self._paired(paired))
        contexts = self._contexts(target, loaded, skills, surroundings) if loaded.files else ()
        self._suggest_paired(loaded, paired)
        saved = self._save(target, _preparation_files(loaded, contexts, checks))
        return PreparedReview(target, loaded, skills, checks, contexts, saved)

    def _paired(self, targets: Sequence[PullRequestTarget]) -> tuple[LoadedPullRequest, ...]:
        loaded = []
        for target in targets:
            self.notify(f"Reading the paired pull request {target}...")
            loaded.append(self.loader.load(target))
        return tuple(loaded)

    def _suggest_paired(self, loaded: LoadedPullRequest, already: Sequence[PullRequestTarget]) -> None:
        """The description usually names the other side of the task; following it is the user's call."""
        self_target = PullRequestTarget(loaded.info.repository, loaded.info.number)
        links = linked_pull_requests(loaded.info.body or "", self.settings.github_host, self_target)
        linked = [target for target in links if target not in already]
        if linked:
            named = ", ".join(str(target) for target in linked)
            self.notify(f"The description links {named}; add --paired to review the contract on both sides.")

    def review(self, prepared: PreparedReview, client: LlmClient) -> ReviewOutcome:
        if not prepared.contexts:
            raise ReviewError("The diff is empty; there is nothing to review", ())
        parts = f" in {len(prepared.contexts)} parts" if len(prepared.contexts) > 1 else ""
        self.notify(
            f"Reviewing {prepared.target}{parts} with {client.label}{self._exploring(prepared.loaded)}; "
            "this can take several minutes..."
        )
        prompts = tuple(context.prompt for context in prepared.contexts)
        try:
            with self._workspace(prepared.target, prepared.loaded) as workspace:
                model_review = request_review(client, prompts, self.settings.verify_findings, workspace)
        except ReviewError as error:
            (raw,) = self._save(prepared.target, {"raw-response.txt": _answers(error.replies)})
            raise ReviewError(f"{error}. The answers are saved to {raw}", error.replies) from None
        report = build_report(prepared.loaded, prepared.contexts, model_review, client.label, self.settings)
        saved = self._save(
            prepared.target,
            {
                "raw-response.txt": _answers(model_review.replies),
                "review.json": report.model_dump_json(indent=2) + "\n",
                "review.md": render_markdown(report, self.settings.review_language),
            },
        )
        return ReviewOutcome(report, saved)

    def recheck(self, target: PullRequestTarget, client: LlmClient) -> FollowUpOutcome:
        """Re-check the findings of the saved review against the commits pushed since it."""
        previous = self.saved_report(target)
        loaded = self.loader.load(target)
        if loaded.info.head_sha == previous.head_sha:
            raise UnchangedBranchError(
                f"{target} is still at {previous.head_sha[:12]}, the revision of the saved review: "
                "there are no new commits to check"
            )
        cache = self.loader.git_cache
        commits = NewCommits(
            previous=previous,
            diff=tuple(parse_diff(cache.changes_between(target, previous.head_sha, loaded.info.head_sha))),
            rewritten=not cache.builds_on(target, previous.head_sha, loaded.info.head_sha),
        )
        if not commits.diff:
            raise UnchangedBranchError(
                f"The commits after {previous.head_sha[:12]} change no files; there is nothing to check"
            )
        if commits.rewritten:
            self.notify(
                f"The branch was rewritten since {previous.head_sha[:12]}: what it now differs in also "
                "contains whatever a rebase brought in from the base branch."
            )
        collected = collect_files(cache, target, loaded)
        context = build_follow_up_context(loaded, collected, self._skills(), commits, self.settings)
        self.notify(
            f"Re-checking {len(previous.findings)} findings of {target} with {client.label}{self._exploring(loaded)}..."
        )
        saved = self._save(target, {"follow-up-context.txt": context.prompt})
        try:
            with self._workspace(target, loaded) as workspace:
                model_follow_up = request_follow_up(client, context.prompt, workspace)
        except ReviewError as error:
            (raw,) = self._save(target, {"follow-up-response.txt": _answers(error.replies)})
            raise ReviewError(f"{error}. The answers are saved to {raw}", error.replies) from None
        report = build_follow_up_report(loaded, commits, model_follow_up, client.label, self.settings)
        saved += self._save(
            target,
            {
                "follow-up-response.txt": _answers(model_follow_up.replies),
                "follow-up.json": report.model_dump_json(indent=2) + "\n",
                "follow-up.md": render_follow_up_markdown(report, self.settings.review_language),
            },
        )
        return FollowUpOutcome(report, saved, commits.diff)

    def saved_report(self, target: PullRequestTarget) -> ReviewReport:
        """The review of an earlier run, so that it can be published without asking the model again."""
        return load_report(report_directory(self.settings.reports_dir, target))

    def evaluate(self, client: LlmClient | None = None) -> EvalSummary:
        """Score the saved reviews against the known defects; with ``client``, review the cases first."""
        cases = load_cases(self.settings.cases_file)
        reports = []
        for case in cases:
            target = self.resolve(case.url, None)
            if client is not None:
                self.review(self.prepare(target), client)
            reports.append(self._scoreable_report(target))
        return score(cases, reports)

    def _scoreable_report(self, target: PullRequestTarget) -> ReviewReport | None:
        """A missing review is a case to run, not a failure of the whole evaluation."""
        try:
            return self.saved_report(target)
        except MissingReportError:
            return None

    def publish_comment(self, target: PullRequestTarget, body: str) -> PublishedComment:
        """Create the comment of this tool for the pull request, or update the one from an earlier review."""
        return CommentPublisher(self.settings).publish(target, body)

    def saved_diff(self, target: PullRequestTarget) -> list[FileDiff]:
        return load_diff(report_directory(self.settings.reports_dir, target))

    def publish_inline(
        self,
        target: PullRequestTarget,
        report: ReviewReport,
        files: Sequence[FileDiff],
        event: ReviewEvent = ReviewEvent.COMMENT,
    ) -> InlinePublication:
        """Publish the findings as comments on lines; findings already published again are left alone."""
        publisher = CommentPublisher(self.settings)
        prepared = self._inline_comments(publisher, target, report.head_sha, report.findings, files)
        if not prepared.comments and not prepared.unanchored:
            return InlinePublication(None, (), prepared.skipped, ())
        body = render_review_body(report, target, prepared.unanchored, self.settings.review_language)
        review = publisher.publish_review(
            target, report.head_sha, body, prepared.comments, event.for_verdict(report.verdict)
        )
        return InlinePublication(review, prepared.posted, prepared.skipped, prepared.unanchored)

    def publish_follow_up(
        self,
        target: PullRequestTarget,
        report: FollowUpReport,
        new_commits: Sequence[FileDiff],
        previous_files: Sequence[FileDiff],
        event: ReviewEvent = ReviewEvent.COMMENT,
    ) -> FollowUpPublication:
        """Answer and resolve the threads of fixed findings, then post one review for the rest.

        Only threads this tool opened are touched, and a thread is answered before it is resolved,
        so a repeated run finds it resolved and leaves it alone.

        A thread somebody has replied in is answered but not resolved. Resolving it would close a
        conversation this tool is only one side of: the reply may say the behaviour is intentional,
        or ask something nobody has answered yet. Whoever is talking there decides when it is over.
        """
        client = ThreadClient(self.settings)
        threads = client.threads(target)
        closed: list[CheckedFinding] = []
        already: list[CheckedFinding] = []
        unmatched: list[CheckedFinding] = []
        discussed: list[CheckedFinding] = []
        for item in report.checked:
            if item.state is not FindingState.FIXED:
                continue
            thread = _thread_of(item.finding, target, report.previous_head_sha, previous_files, threads)
            if thread is None:
                unmatched.append(item)
                continue
            if thread.is_resolved:
                already.append(item)
                continue
            client.reply(target, thread.id, render_thread_reply(item, report.head_sha, self.settings.review_language))
            if thread.answered_by_others:
                discussed.append(item)
                continue
            client.resolve(target, thread.id)
            closed.append(item)
        publisher = CommentPublisher(self.settings)
        prepared = self._inline_comments(publisher, target, report.head_sha, report.new_findings, new_commits)
        body = render_follow_up_review_body(report, target, prepared.unanchored, self.settings.review_language)
        review = publisher.publish_review(
            target, report.head_sha, body, prepared.comments, event.for_verdict(report.verdict)
        )
        return FollowUpPublication(
            review, tuple(closed), tuple(already), tuple(unmatched), prepared.posted, tuple(discussed)
        )

    def _inline_comments(
        self,
        publisher: CommentPublisher,
        target: PullRequestTarget,
        head_sha: str,
        findings: Sequence[Finding],
        files: Sequence[FileDiff],
    ) -> _PreparedComments:
        published = publisher.published_inline_markers(target) if findings else set()
        comments: list[InlineComment] = []
        posted: list[Finding] = []
        skipped: list[Finding] = []
        unanchored: list[Finding] = []
        for finding in findings:
            anchor = anchor_of(finding, files)
            if anchor is None:
                unanchored.append(finding)
                continue
            body = render_inline_comment(finding, target, head_sha, anchor, self.settings.review_language)
            if body.splitlines()[0] in published:
                skipped.append(finding)
                continue
            comments.append(InlineComment(anchor.path, anchor.line, body, anchor.start_line))
            posted.append(finding)
        return _PreparedComments(comments, tuple(posted), tuple(skipped), tuple(unanchored))

    @contextmanager
    def _workspace(self, target: PullRequestTarget, loaded: LoadedPullRequest) -> Iterator[Path | None]:
        """A worktree of the head commit for the model to read, or nothing when it may not."""
        if not self.settings.explore_repository:
            yield None
            return
        with self.loader.git_cache.worktree(target, loaded.info.base_sha, loaded.info.head_sha) as directory:
            yield directory

    def _exploring(self, loaded: LoadedPullRequest) -> str:
        if not self.settings.explore_repository:
            return ""
        return f", reading the repository at {loaded.info.head_sha[:12]}"

    def _skills(self) -> tuple[Skill, ...]:
        if self.settings.skills_dir is None:
            return ()
        return tuple(load_skills(self.settings.skills_dir, self.settings.skills))

    def _checks(self, target: PullRequestTarget, loaded: LoadedPullRequest) -> ChecksReport | None:
        info = loaded.info
        if info.is_cross_repository and not self.confirm(
            f"{target} comes from the fork {info.head_repository}. Local checks execute its build scripts inside "
            "the container, where they can read the mounted files. Continue?"
        ):
            self.notify("Warning: local checks were skipped because they were not confirmed")
            return None
        tasks = ", ".join(self.settings.check_tasks)
        self.notify(f"Running Gradle {tasks} at {info.head_sha[:12]}; this can take a while...")
        return GradleChecks(self.settings, self.loader.git_cache).run_checks(target, info.base_sha, info.head_sha)

    def _contexts(
        self,
        target: PullRequestTarget,
        loaded: LoadedPullRequest,
        skills: tuple[Skill, ...],
        surroundings: Surroundings,
    ) -> tuple[ReviewContext, ...]:
        collected = collect_files(self.loader.git_cache, target, loaded)
        return build_contexts(loaded, collected, skills, self.settings, surroundings)

    def _open_threads(self, target: PullRequestTarget) -> tuple[ReviewThread, ...]:
        """What people have already said on the pull request; unreachable threads are not fatal."""
        try:
            return ThreadClient(self.settings).threads(target)
        except GitHubError as error:
            self.notify(f"Could not read the review threads of {target}, reviewing without them: {error}")
            return ()

    def _save(self, target: PullRequestTarget, files: Mapping[str, str]) -> tuple[Path, ...]:
        directory = report_directory(self.settings.reports_dir, target)
        return tuple(write_report_file(directory, name, content) for name, content in files.items())


def _thread_of(
    finding: Finding,
    target: PullRequestTarget,
    previous_head_sha: str,
    previous_files: Sequence[FileDiff],
    threads: Sequence[ReviewThread],
) -> ReviewThread | None:
    """The thread the earlier finding was published in, found by the marker of its comment."""
    anchor = anchor_of(finding, previous_files)
    if anchor is None:
        return None
    marker = inline_marker(target, previous_head_sha, anchor.path, anchor.line)
    return next((thread for thread in threads if thread.carries(marker)), None)


def _preparation_files(
    loaded: LoadedPullRequest,
    contexts: Sequence[ReviewContext],
    checks: ChecksReport | None,
) -> dict[str, str]:
    files = {"metadata.json": loaded.snapshot().model_dump_json(indent=2) + "\n", "diff.patch": loaded.diff}
    if contexts:
        files |= {_context_file(number, len(contexts)): item.prompt for number, item in enumerate(contexts, start=1)}
        files |= {"validation.txt": checks_summary(checks)}
    if checks is not None:
        files |= checks.logs
    return files


def _context_file(number: int, total: int) -> str:
    """A change that fits keeps the familiar name; a split one numbers its parts."""
    return "context.txt" if total == 1 else f"context-{number}.txt"


def _answers(replies: tuple[LlmReply, ...]) -> str:
    """Every answer of the model, including a retry and the re-check of the findings."""
    if len(replies) == 1:
        return replies[0].text
    return "\n\n".join(f"----- answer {number} -----\n\n{reply.text}" for number, reply in enumerate(replies, 1))
