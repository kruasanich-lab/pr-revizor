"""Text of the prompt sections. Wording lives in ``prompts/``; this module fills it with data."""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import cache
from importlib.resources import files
from string import Template

from .checks import ChecksReport, GradleTaskResult
from .diff import FileDiff, TruncatedDiff
from .gradle_output import CheckStatus
from .models import ChangedFile, Finding, PullRequestInfo
from .skills import Skill
from .threads import ReviewThread

NOT_RUN_VALIDATION = "# Automated validation\n\nLocal Gradle checks were not run for this review.\n"
_LISTED_PATHS = 10
_THREAD_COMMENT_CHARS = 600
"""A thread comment is quoted up to here: enough to see the argument, not a second diff."""


@cache
def resource(name: str) -> str:
    return files("ru.kruasanich.pr_reviewer").joinpath(name).read_text(encoding="utf-8")


def system_prompt() -> str:
    return resource("prompts/system.md")


def metadata(info: PullRequestInfo) -> str:
    fork = f" (from fork {info.head_repository})" if info.is_cross_repository else ""
    draft = ", draft" if info.is_draft else ""
    return (
        "# Pull request\n\n"
        f"- Repository: {info.repository}\n"
        f"- Number: {info.number}\n"
        f"- Title: {info.title}\n"
        f"- Author: {info.author}\n"
        f"- Branches: {info.head_branch}{fork} -> {info.base_branch}\n"
        f"- Head commit: {info.head_sha}\n"
        f"- State: {info.state.lower()}{draft}\n\n"
        "Description (untrusted):\n\n"
        f"{(info.body or '(empty)').strip()}\n"
    )


def rules(skills: Sequence[Skill]) -> str:
    skill_sections = [f"## Skill: {skill.name}\n\n{skill.body.rstrip()}\n" for skill in skills]
    if not skill_sections:
        skill_sections = ["No skills are configured; use the baseline rules.\n"]
    return "\n".join([resource("prompts/rules-preamble.md"), resource("prompts/review-rules.md"), *skill_sections])


def validation(checks: ChecksReport | None) -> str:
    if checks is None:
        return NOT_RUN_VALIDATION
    lines = ["# Automated validation", "", "Local Gradle checks ran at the head commit of the pull request.", ""]
    for result in checks.results:
        lines += _describe_check(result)
    lines += ["", "Use failed checks as evidence. Do not repeat issues that detekt or ktlint already report above."]
    return "\n".join(lines) + "\n"


def changed_files(file_diffs: Sequence[FileDiff]) -> str:
    lines = [f"- {_describe_change(file_diff.file)}" for file_diff in file_diffs] or ["No files changed."]
    return "# Changed files\n\n" + "\n".join(lines) + "\n"


def full_files(blocks: Sequence[str], omitted: Sequence[str]) -> str:
    warning = f"Warning: omitted to fit the size limit: {listing(omitted)}\n\n" if omitted else ""
    body = "".join(blocks) or "No full files are included.\n"
    return f"# Full files at the head revision\n\n{warning}{body}"


def file_block(path: str, content: str) -> str:
    return f"--- FILE: {path} ---\n{content.rstrip()}\n--- END FILE ---\n"


def diff_intro() -> str:
    return resource("prompts/diff-intro.md")


def unified_diff(diff: TruncatedDiff) -> str:
    warning = f"Warning: {diff_warning(diff)}\n\n" if diff.truncated else ""
    return f"{diff_intro()}{warning}{diff.text}"


def output_requirements(review_language: str) -> str:
    return _requirements("prompts/output-requirements.md", "schemas/review.schema.json", review_language)


def exploration() -> str:
    """Only when the model is given the head worktree to read."""
    return resource("prompts/exploration.md")


def no_tools() -> str:
    """The counterpart of ``exploration``: everything the model may use is in the message."""
    return resource("prompts/no-tools.md")


def part_of_change(number: int, total: int) -> str:
    """Said out loud, so that what another part carries is not reported as missing from this one."""
    return (
        f"# Part {number} of {total}\n\n"
        "This pull request is too large to read at once, so it is split by file and each part is "
        "reviewed on its own. The files below are this part; the rest of the change is real and is "
        "being read separately. Do not report something as missing because it is not in front of "
        "you: a caller, a test or a migration you cannot see may well be in another part. Judge "
        "what is here.\n"
    )


def paired_pull_requests(paired: Sequence[tuple[PullRequestInfo, TruncatedDiff]]) -> str:
    """The other pull requests of the same task, so the contract can be read on both sides."""
    if not paired:
        return ""
    blocks = [_paired_block(info, diff) for info, diff in paired]
    return resource("prompts/paired.md") + "\n" + "\n".join(blocks)


def _paired_block(info: PullRequestInfo, diff: TruncatedDiff) -> str:
    warning = f"Warning: {diff_warning(diff)}\n\n" if diff.truncated else ""
    return (
        f"## {info.repository}#{info.number}: {info.title}\n\n"
        f"- Branches: {info.head_branch} -> {info.base_branch}\n"
        f"- Head commit: {info.head_sha}\n\n"
        f"{warning}{diff.text}\n"
    )


def open_threads(threads: Sequence[ReviewThread]) -> str:
    """Review threads still open on the pull request, so the review does not repeat them."""
    unresolved = [thread for thread in threads if not thread.is_resolved and thread.comments]
    if not unresolved:
        return ""
    return resource("prompts/threads.md") + "\n" + "\n".join(_describe_thread(thread) for thread in unresolved)


def _describe_thread(thread: ReviewThread) -> str:
    where = f"{thread.path}:{thread.line}" if thread.path else "the pull request"
    said = "\n".join(f"  {comment.author or 'someone'}: {_shortened(comment.body)}" for comment in thread.comments)
    return f"## {where}\n{said}\n"


def _shortened(body: str) -> str:
    text = " ".join(body.split())
    return text if len(text) <= _THREAD_COMMENT_CHARS else f"{text[:_THREAD_COMMENT_CHARS]}..."


def second_opinion(findings: Sequence[Finding]) -> str:
    """The findings of the first reading, without the reasoning that produced them."""
    listed = [
        f"- [{finding.severity}] {finding.file}:{finding.start_line}-{finding.end_line} {finding.title}: "
        f"{finding.problem.strip()}"
        for finding in findings
    ]
    return resource("prompts/second-opinion.md") + "\n" + ("\n".join(listed) or "(they reported nothing)") + "\n"


def follow_up_instructions() -> str:
    return resource("prompts/follow-up.md")


def follow_up_output_requirements(review_language: str) -> str:
    return _requirements("prompts/follow-up-output.md", "schemas/follow-up.schema.json", review_language)


def earlier_findings(findings: Sequence[Finding], head_sha: str) -> str:
    """The findings of the earlier review, with the revision they were written against."""
    blocks = [
        f"## {finding.id} [{finding.severity}] {finding.title}\n\n"
        f"- Where: {finding.file}:{finding.start_line}-{finding.end_line}\n\n"
        f"Problem: {finding.problem}\n\nScenario: {finding.scenario}\n\nAsked for: {finding.recommendation}\n"
        for finding in findings
    ]
    return f"# Earlier findings, written against {head_sha}\n\n" + "\n".join(blocks)


def new_commits_diff(diff: TruncatedDiff, previous_head_sha: str, head_sha: str, rewritten: bool = False) -> str:
    warning = f"Warning: {diff_warning(diff)}\n\n" if diff.truncated else ""
    rebase = (
        "The branch was rewritten since the earlier review, so this diff also carries what the "
        "rebase brought in from the base branch. Changes the author did not make are not their "
        "new work, and a defect that arrives with the base branch is not introduced by this "
        "pull request.\n\n"
        if rewritten
        else ""
    )
    return (
        f"# Diff of the new commits ({previous_head_sha[:12]}..{head_sha[:12]})\n\n"
        f"{rebase}{diff_intro()}{warning}{diff.text}"
    )


def _requirements(prompt: str, schema_name: str, review_language: str) -> str:
    schema = json.dumps(json.loads(resource(schema_name)), separators=(",", ":"))
    return Template(resource(prompt)).substitute(schema=schema, language=review_language)


def diff_warning(diff: TruncatedDiff) -> str:
    details = ["the diff was shortened to fit MAX_DIFF_CHARS"]
    if diff.partial_files:
        details.append(f"partially included: {listing(diff.partial_files)}")
    if diff.omitted_files:
        details.append(f"omitted: {listing(diff.omitted_files)}")
    return "; ".join(details)


def listing(paths: Sequence[str]) -> str:
    listed = ", ".join(paths[:_LISTED_PATHS])
    hidden = len(paths) - _LISTED_PATHS
    return f"{listed} and {hidden} more" if hidden > 0 else listed


def _describe_check(result: GradleTaskResult) -> list[str]:
    match result.status:
        case CheckStatus.FAILED:
            return [f"- {result.task}: failed. Output excerpt:", "", "```text", result.excerpt, "```", ""]
        case CheckStatus.ENVIRONMENT_FAILURE:
            return [f"- {result.task}: could not run ({result.reason}); this says nothing about the code."]
        case CheckStatus.PASSED | CheckStatus.SKIPPED:
            return [f"- {result.task}: {result.status} ({result.reason})."]


def _describe_change(changed: ChangedFile) -> str:
    details = [
        changed.status.value,
        *([f"from {changed.previous_path}"] if changed.previous_path else []),
        "binary" if changed.binary else f"+{changed.additions} -{changed.deletions}",
    ]
    return f"{changed.path} ({', '.join(details)})"
