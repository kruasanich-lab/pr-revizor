"""Command line interface: parses options, runs the pipeline and maps expected failures to exit codes."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer

from . import console
from .config import ConfigError, Settings, load_settings, remove_secrets_from_environment
from .diff import FileDiff
from .doctor import Doctor, Status
from .errors import ReviewerError
from .evaluation import load_cases
from .llm import LlmClient
from .llm.clients import client_from_settings
from .models import FindingState, ReviewEvent, ReviewReport
from .pipeline import FollowUpOutcome, ReviewPipeline
from .pull_requests import PullRequestLoader
from .report import render_comment
from .targets import PullRequestTarget

app = typer.Typer(
    help="Review GitHub pull requests in Kotlin and Spring Boot repositories with an LLM.",
    no_args_is_help=True,
    add_completion=False,
)

_FAILURE = 1
_CONFIGURATION_FAILURE = 2

PullRequestArgument = Annotated[str, typer.Argument(help="Pull request number or URL.", show_default=False)]
RepoOption = Annotated[str | None, typer.Option("--repo", help="Repository as owner/name.", show_default=False)]
SkillsDirOption = Annotated[
    Path | None,
    typer.Option("--skills-dir", help="Directory with review skills (<name>/SKILL.md). Overrides SKILLS_DIR."),
]
SkillOption = Annotated[
    list[str] | None,
    typer.Option("--skill", help="Skill to use; repeat for several. Overrides SKILLS. Default: every skill."),
]
MaxDiffCharsOption = Annotated[
    int | None, typer.Option("--max-diff-chars", min=1, help="Diff size sent to the model. Overrides MAX_DIFF_CHARS.")
]
MaxContextCharsOption = Annotated[
    int | None,
    typer.Option("--max-context-chars", min=1, help="Context size sent to the model. Overrides MAX_CONTEXT_CHARS."),
]
ModelOption = Annotated[str | None, typer.Option("--model", help="Model id. Overrides CURSOR_MODEL or OPENAI_MODEL.")]
ModelParamOption = Annotated[
    list[str] | None,
    typer.Option(
        "--model-param",
        help="Model parameter name=value; repeatable. Overrides CURSOR_MODEL_PARAMS or OPENAI_MODEL_PARAMS.",
    ),
]
RunChecksOption = Annotated[
    bool, typer.Option("--run-checks", help="Run local Gradle checks at the head commit. Overrides RUN_LOCAL_CHECKS.")
]
CheckTaskOption = Annotated[
    list[str] | None, typer.Option("--check-task", help="Gradle task to run; repeatable. Overrides CHECK_TASKS.")
]
YesOption = Annotated[
    bool, typer.Option("--yes", help="Answer yes to confirmations: fork build scripts, publishing the comment.")
]
NoVerifyOption = Annotated[
    bool,
    typer.Option("--no-verify", help="Skip the second, independent reading. Overrides VERIFY_FINDINGS."),
]
PublishCommentOption = Annotated[
    bool,
    typer.Option("--publish-comment", help="Publish the review as one GitHub comment after a confirmation."),
]
InlineOption = Annotated[
    bool, typer.Option("--inline", help="Publish the findings as comments on the lines instead of one comment.")
]
PublishInlineOption = Annotated[
    bool,
    typer.Option("--publish-inline", help="Publish the findings as comments on the lines, after a confirmation."),
]
PublishFollowUpOption = Annotated[
    bool,
    typer.Option(
        "--publish",
        help="Answer and resolve the threads of fixed findings and post the follow-up review, after a confirmation.",
    ),
]
PairedOption = Annotated[
    list[str] | None,
    typer.Option(
        "--paired",
        help="Pull request of the same task in another repository; repeatable. Its diff joins the context.",
    ),
]
CasesFileOption = Annotated[
    Path | None,
    typer.Option("--cases", help="File of pull requests whose defects are known. Overrides CASES_FILE."),
]
ReviewCasesOption = Annotated[
    bool,
    typer.Option("--review", help="Review every case again before scoring; costs one full run per case."),
]
EventOption = Annotated[
    ReviewEvent | None,
    typer.Option(
        "--event",
        help="How to submit the review on the lines: comment, request-changes, approve, "
        "or auto to follow the verdict. Overrides REVIEW_EVENT.",
    ),
]
EnvFileOption = Annotated[
    Path | None,
    typer.Option(
        "--env-file", help="Path to the .env file. Defaults to $PR_REVIEWER_ENV_FILE, then ~/.pr-reviewer/.env."
    ),
]


@app.callback()
def main(ctx: typer.Context, env_file: EnvFileOption = None) -> None:
    ctx.obj = env_file


@app.command()
def doctor(
    ctx: typer.Context,
    skills_dir: SkillsDirOption = None,
    skill: SkillOption = None,
    model: ModelOption = None,
    model_param: ModelParamOption = None,
    run_checks: RunChecksOption = False,
) -> None:
    """Check the local environment and configuration."""
    with _expected_failures():
        settings = _settings(
            ctx,
            SKILLS_DIR=skills_dir,
            SKILLS=skill,
            **_model_overrides(model, model_param),
            RUN_LOCAL_CHECKS=True if run_checks else None,
        )
    results = Doctor(settings).run_checks()
    console.print_doctor(results)
    if any(result.status is Status.FAIL for result in results):
        raise typer.Exit(code=_FAILURE)


@app.command()
def context(
    ctx: typer.Context,
    pull_request: PullRequestArgument,
    repo: RepoOption = None,
    skills_dir: SkillsDirOption = None,
    skill: SkillOption = None,
    max_diff_chars: MaxDiffCharsOption = None,
    max_context_chars: MaxContextCharsOption = None,
    run_checks: RunChecksOption = False,
    check_task: CheckTaskOption = None,
    paired: PairedOption = None,
    yes: YesOption = False,
) -> None:
    """Build the review context without calling the LLM."""
    with _expected_failures():
        settings = _settings(
            ctx, **_context_overrides(skills_dir, skill, max_diff_chars, max_context_chars, run_checks, check_task)
        )
        pipeline = _pipeline(settings, yes)
        prepared = pipeline.prepare(pipeline.resolve(pull_request, repo), _paired_targets(pipeline, paired))
        console.print_preparation(prepared, settings)


@app.command()
def review(
    ctx: typer.Context,
    pull_request: PullRequestArgument,
    repo: RepoOption = None,
    skills_dir: SkillsDirOption = None,
    skill: SkillOption = None,
    max_diff_chars: MaxDiffCharsOption = None,
    max_context_chars: MaxContextCharsOption = None,
    run_checks: RunChecksOption = False,
    check_task: CheckTaskOption = None,
    yes: YesOption = False,
    model: ModelOption = None,
    model_param: ModelParamOption = None,
    publish_comment: PublishCommentOption = False,
    publish_inline: PublishInlineOption = False,
    event: EventOption = None,
    no_verify: NoVerifyOption = False,
    paired: PairedOption = None,
) -> None:
    """Review a pull request with the LLM and save the reports. Publishing needs --publish-comment."""
    with _expected_failures():
        settings = _settings(
            ctx,
            **_context_overrides(skills_dir, skill, max_diff_chars, max_context_chars, run_checks, check_task),
            **_model_overrides(model, model_param),
            REVIEW_EVENT=event,
            VERIFY_FINDINGS=False if no_verify else None,
        )
        client = client_from_settings(settings)
        pipeline = _pipeline(settings, yes)
        prepared = pipeline.prepare(pipeline.resolve(pull_request, repo), _paired_targets(pipeline, paired))
        console.print_preparation(prepared, settings)
        if not prepared.contexts:
            console.notify("Nothing to review: the diff is empty.")
            return
        outcome = pipeline.review(prepared, client)
        console.print_review(outcome)
        if publish_comment:
            _publish(pipeline, prepared.target, outcome.report, assume_yes=yes, language=settings.review_language)
        if publish_inline:
            _publish_inline(
                pipeline,
                prepared.target,
                outcome.report,
                list(prepared.loaded.files),
                assume_yes=yes,
                event=settings.review_event,
            )


@app.command()
def recheck(
    ctx: typer.Context,
    pull_request: PullRequestArgument,
    repo: RepoOption = None,
    skills_dir: SkillsDirOption = None,
    skill: SkillOption = None,
    max_diff_chars: MaxDiffCharsOption = None,
    max_context_chars: MaxContextCharsOption = None,
    model: ModelOption = None,
    model_param: ModelParamOption = None,
    publish: PublishFollowUpOption = False,
    event: EventOption = None,
    yes: YesOption = False,
) -> None:
    """Re-check the saved review against the commits pushed since it. Publishing needs --publish."""
    with _expected_failures():
        settings = _settings(
            ctx,
            SKILLS_DIR=skills_dir,
            SKILLS=skill,
            MAX_DIFF_CHARS=max_diff_chars,
            MAX_CONTEXT_CHARS=max_context_chars,
            **_model_overrides(model, model_param),
            REVIEW_EVENT=event,
        )
        client = client_from_settings(settings)
        pipeline = _pipeline(settings, yes)
        target = pipeline.resolve(pull_request, repo)
        outcome = pipeline.recheck(target, client)
        console.print_follow_up(outcome)
        if publish:
            _publish_follow_up(pipeline, target, outcome, assume_yes=yes, event=settings.review_event)


@app.command(name="eval")
def evaluate(
    ctx: typer.Context,
    cases_file: CasesFileOption = None,
    review: ReviewCasesOption = False,
    model: ModelOption = None,
    model_param: ModelParamOption = None,
    yes: YesOption = False,
) -> None:
    """Score the saved reviews against pull requests whose defects are known. --review re-runs them first."""
    with _expected_failures():
        settings = _settings(ctx, CASES_FILE=cases_file, **_model_overrides(model, model_param))
        pipeline = _pipeline(settings, yes)
        client = _client_for_cases(settings, assume_yes=yes) if review else None
        if review and client is None:
            return
        console.print_evaluation(pipeline.evaluate(client))


def _model_overrides(model: str | None, params: list[str] | None) -> dict[str, object]:
    return {"CURSOR_MODEL": model, "CURSOR_MODEL_PARAMS": params, "OPENAI_MODEL": model, "OPENAI_MODEL_PARAMS": params}


def _client_for_cases(settings: Settings, assume_yes: bool) -> LlmClient | None:
    """Reviewing every case costs a full run each, so the number of them is said before any is started."""
    cases = load_cases(settings.cases_file)
    client = client_from_settings(settings)
    question = f"Review {len(cases)} pull requests again with {client.label}?"
    return client if console.confirmation(assume_yes)(question) else None


@app.command()
def publish(
    ctx: typer.Context,
    pull_request: PullRequestArgument,
    repo: RepoOption = None,
    yes: YesOption = False,
    inline: InlineOption = False,
    event: EventOption = None,
) -> None:
    """Publish the review saved by an earlier run, without asking the model again."""
    with _expected_failures():
        settings = _settings(ctx, REVIEW_EVENT=event)
        pipeline = _pipeline(settings, yes)
        target = pipeline.resolve(pull_request, repo)
        report = pipeline.saved_report(target)
        if inline:
            _publish_inline(
                pipeline, target, report, pipeline.saved_diff(target), assume_yes=yes, event=settings.review_event
            )
            return
        _publish(pipeline, target, report, assume_yes=yes, language=settings.review_language)


def _publish(
    pipeline: ReviewPipeline,
    target: PullRequestTarget,
    report: ReviewReport,
    assume_yes: bool,
    language: str,
) -> None:
    body = render_comment(report, target, language)
    console.print_comment(body)
    if not console.confirmation(assume_yes)(f"Publish this comment to {target}?"):
        console.notify("Nothing was published.")
        return
    published = pipeline.publish_comment(target, body)
    console.notify(f"{'Updated' if published.updated else 'Published'}: {published.url}")


def _publish_inline(
    pipeline: ReviewPipeline,
    target: PullRequestTarget,
    report: ReviewReport,
    files: Sequence[FileDiff],
    assume_yes: bool,
    event: ReviewEvent,
) -> None:
    if not report.findings:
        console.notify("There are no findings to publish on lines.")
        return
    submitted = event.for_verdict(report.verdict)
    question = f"Publish {len(report.findings)} findings on the lines of {target}, {submitted.consequence}?"
    if not console.confirmation(assume_yes)(question):
        console.notify("Nothing was published.")
        return
    console.print_inline(pipeline.publish_inline(target, report, files, event))


def _publish_follow_up(
    pipeline: ReviewPipeline,
    target: PullRequestTarget,
    outcome: FollowUpOutcome,
    assume_yes: bool,
    event: ReviewEvent,
) -> None:
    report = outcome.report
    closing = sum(1 for checked in report.checked if checked.state is FindingState.FIXED)
    submitted = event.for_verdict(report.verdict)
    question = (
        f"Close {closing} threads of {target} and post the follow-up review "
        f"with {len(report.new_findings)} new findings, {submitted.consequence}?"
    )
    if not console.confirmation(assume_yes)(question):
        console.notify("Nothing was published.")
        return
    publication = pipeline.publish_follow_up(target, report, outcome.new_commits, pipeline.saved_diff(target), event)
    console.print_follow_up_publication(publication)


def _paired_targets(pipeline: ReviewPipeline, paired: Sequence[str] | None) -> tuple[PullRequestTarget, ...]:
    return tuple(pipeline.resolve(reference, None) for reference in paired or ())


def _context_overrides(
    skills_dir: Path | None,
    skills: list[str] | None,
    max_diff_chars: int | None,
    max_context_chars: int | None,
    run_checks: bool,
    check_tasks: list[str] | None,
) -> dict[str, object]:
    return {
        "SKILLS_DIR": skills_dir,
        "SKILLS": skills,
        "MAX_DIFF_CHARS": max_diff_chars,
        "MAX_CONTEXT_CHARS": max_context_chars,
        # An absent flag must not override RUN_LOCAL_CHECKS=true from the environment.
        "RUN_LOCAL_CHECKS": True if run_checks else None,
        "CHECK_TASKS": check_tasks,
    }


def _pipeline(settings: Settings, assume_yes: bool) -> ReviewPipeline:
    return ReviewPipeline(
        settings=settings,
        loader=PullRequestLoader.create(settings),
        confirm=console.confirmation(assume_yes),
        notify=console.notify,
    )


def _settings(ctx: typer.Context, **overrides: object) -> Settings:
    settings = load_settings(env_file=ctx.obj, overrides=overrides)
    remove_secrets_from_environment()
    return settings


@contextmanager
def _expected_failures() -> Iterator[None]:
    try:
        yield
    except ConfigError as failure:
        console.error(f"Configuration error: {failure}")
        raise typer.Exit(code=_CONFIGURATION_FAILURE) from None
    except ReviewerError as failure:
        console.error(str(failure))
        raise typer.Exit(code=_FAILURE) from None
