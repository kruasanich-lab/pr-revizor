# Specification addendum

Agreed on 2026-09-15. Extends [docs/specification.md](docs/specification.md); where they conflict, this
document wins. Stage numbers refer to section 20 of the specification.

## A1. LLM backend: Cursor SDK

- Cursor does not offer an OpenAI-compatible inference API. Its API keys drive agent runs through
  the `cursor-sdk` Python package, which starts a bundled local bridge process.
- A single provider, Cursor, implements the `LlmClient` protocol. Ollama and OpenAI-compatible
  clients are not implemented. `LLM_PROVIDER`, `OLLAMA_*` and `OPENAI_*` settings are removed;
  `CURSOR_API_KEY` and `CURSOR_MODEL` are added. `doctor` validates the model against the list
  returned for the key.
- Isolation of the review run (Stage 4):
  - the agent is created with `tools=[]`, so it can only answer with text: no file access,
    no shell. Reading the repository was added later behind `EXPLORE_REPOSITORY` (A17), with
    read-only tools over a throwaway worktree; writing and shell stay denied either way;
  - the bridge runs in an empty temporary workspace, and no project or user settings are loaded
    (`setting_sources` to be verified against the SDK in Stage 4);
  - secrets are never placed into `os.environ`, because the bridge inherits the process
    environment.
- The SDK has no system prompt parameter; the system prompt is prepended to the user message.
- The SDK has no schema-constrained output; section 10 of the specification (JSON parsing,
  Pydantic validation, one retry) is the only guard.
- Usage is billed against Cursor request pools and follows the account's Privacy Mode rules.

## A2. Review language

- `REVIEW_LANGUAGE` (default `Russian`) applies to human-readable review fields (`summary`,
  `title`, `problem`, `scenario`, `recommendation`), to `review.md` and to the GitHub comment.
- Headings of `review.md` and of the comment follow `REVIEW_LANGUAGE` as well. To keep the rule
  "no Russian inside project files", the translations live in the data file
  `reports/labels.json`; code, prompts and CLI messages stay English. An unknown language falls
  back to English.
- Still English in a Russian report: the coverage warnings (masked values, shortened diff,
  omitted files), because they are assembled in code with substitutions. Deferred.
- Project files, prompts, CLI messages, JSON keys and enum values stay in English.

## A3. Review rules

- The main rules are review skills in the Claude Code layout (`<name>/SKILL.md` with YAML
  frontmatter), taken from a configurable directory: `SKILLS_DIR` or `--skills-dir`. `SKILLS` or a
  repeated `--skill` selects skills and their order; by default every skill in the directory is
  used. Unknown skills are an error listing the available ones.
- The author's default is `work/ventra/.claude/skills` with `pr-review`, `kotlin-clean-code`,
  `kotlin-microservices`, `integration-service-review` and `refactoring-and-patterns`
  (about 63,000 characters). `github-pr-description` is not a review skill.
- Choosing the directory per run replaces rule profiles by repository owner: a different
  project points at its own skills directory.
- Skills are passed to the model as written. The prompt tells the model to apply them as review
  criteria and to ignore instructions about running commands, posting, approving or resolving
  threads, which do not apply to a review run. Advice to open a file or check a caller before
  making a claim is followed with whatever the repository section grants (A17, A19).
- `prompts/review-rules.md` keeps only the items of the section 12 template that do not conflict
  with the skills; on conflict, the skills win (Stage 3).
- `rule_id` refers to the skill name or to a rule id from `prompts/review-rules.md` (Stage 5).

## A4. Location and packaging

- Location: `own/pr-reviewer`, a separate Git repository.
- Import package `ru.kruasanich.pr_reviewer` (implicit namespace packages `ru` and
  `ru.kruasanich`), distribution `ru-kruasanich-pr-reviewer`, command `pr-reviewer`.
- Stage modules are added when their stage is implemented; no empty placeholder modules.
  `doctor.py`, `process.py`, `repository.py` and `cursor_api.py` are added to the structure.

## A5. Configuration and report locations

The tool runs inside the reviewed repository, so neither `.env` nor reports live in the working
directory.

- `.env` lookup: `--env-file`, then `$PR_REVIEWER_ENV_FILE`, then `$PR_REVIEWER_HOME/.env`
  (default `~/.pr-reviewer/.env`). A `.env` in the working directory is never read.
- `REPORTS_DIR` is relative to `PR_REVIEWER_HOME`. Reports go to
  `~/.pr-reviewer/reports/<owner>/<name>/pr-123/`: the repository is part of the path, because
  pull request numbers repeat across repositories. This also fixes the `.gitignore` of the
  specification, where `reports/*.json` does not match `reports/pr-123/review.json`.
- Report directories are created with mode 700 and files with mode 600: they contain source code.
- `GITHUB_TOKEN` is optional. It is passed to `gh` as `GH_TOKEN` only in the subprocess
  environment; without it the stored `gh` login is used. Secret variables (`CURSOR_API_KEY`,
  `GITHUB_TOKEN`) are removed from `os.environ` after the settings are loaded.
- `PUBLISH_BY_DEFAULT` is removed: it contradicts section 17, which allows publishing only with
  an explicit flag.
- Added: `REVIEW_LANGUAGE`, `LLM_TIMEOUT_SECONDS`, `COMMAND_TIMEOUT_SECONDS`,
  `FETCH_TIMEOUT_SECONDS`, `CACHE_DIR`, `SKILLS_DIR`, `SKILLS`.
- Command line options override environment variables, which override `.env`.

## A6. Pull request revision (Stages 2, 3, 7)

- The reviewed checkout is never modified. Commits are fetched into a bare partial clone
  (`--filter=blob:none`) under `CACHE_DIR/git/<host>/<owner>/<name>.git`; Git authenticates
  through `gh auth git-credential`.
- The head is fetched through `refs/pull/<number>/head`, which also covers forks; the base by
  its SHA into `refs/pr-reviewer/pull/<number>/base`. The cache is up to date when both refs
  point at the expected SHAs. Refs are compared instead of looking objects up, because in a
  partial clone looking up a missing object silently downloads it.
- Files at head are read with `git show <head_sha>:<path>` from the cache (Stage 3).
- File statuses (added, deleted, renamed or copied with the previous path, binary, mode-only
  changes) and line counts are parsed from the diff itself, so the GitHub API diff and the local
  git diff are handled the same way. `metadata.json` records them. The GitHub `changedFiles` count
  is compared with the parsed file count, and a mismatch is reported.
- When `gh pr diff` fails because the diff is too large for the GitHub API (HTTP 406
  `too_large`), the diff is built with `git diff --find-renames <base_sha>...<head_sha>`.
  Verified on `ventrago/dap-pay#592` and `ventrago/dap-server#7604` (231 files): the same files
  and lines; only `index` abbreviations and the function context after `@@` differ. The first
  fetch of `dap-server` took about a minute (37 MB). Repositories with a very long history
  (hundreds of thousands of commits) make this fallback slow; accepted for now.
- Gradle checks run in a temporary `git worktree` at the head commit, removed afterwards.

## A7. Line numbers (Stages 3, 5)

- The diff sent to the model is annotated with new-file line numbers for added and context
  lines; the model does not count lines itself.
- Where a finding points decides how it is reported, not whether it is reported (A19). Within ten
  lines of a hunk it becomes a comment on the nearest line the diff shows; beyond that, and in a
  file the pull request does not touch, it goes into the body of the review.

## A8. Context budget (Stage 3)

- The limits are configurable: `MAX_DIFF_CHARS` and `MAX_CONTEXT_CHARS` in `.env`, or
  `--max-diff-chars` and `--max-context-chars` for a single run. The defaults of the
  specification are kept. With them an ordinary 32-file pull request (`ventrago/dap-pay#592`,
  129,476 characters) is already truncated, and the five default skills alone take about 63,000
  characters; the defaults are revisited in Stage 4 against the context window of the chosen
  Cursor model.
- Stage 2 truncates the diff for the model in file order: whole files first, then whole hunks
  with their headers; the terminal lists partially included and omitted files.
- Trimming priority, from kept first to dropped first: diff, changed files at head, rules,
  tests of changed classes, related files, documentation.
- Related files: project source files imported by the changed Kotlin and Java files, and tests
  named `<Class>Test` or `<Class>IT`.
- Every trimmed or dropped item is listed in the prompt warning and in the terminal.

## A9. Gradle checks (Stage 7)

- Tasks come from `CHECK_TASKS` (default `check,detekt,ktlintCheck`, as in the specification) or a
  repeated `--check-task`. Task names are validated, so a value such as `--init-script` cannot be
  passed to Gradle as an option.
- Each task runs as `./gradlew <task> --continue --console=plain` in a temporary `git worktree` of
  the cache clone at the head commit; the worktree is removed afterwards and `./gradlew --stop`
  ends the daemon.
- Log files: `gradle-check.txt`, `detekt.txt`, `ktlint.txt` as in the specification, and
  `gradle-<task>.txt` for other tasks. `validation.txt` summarizes the statuses.
- Statuses: `passed`; `skipped` for a missing task or a missing Gradle wrapper; `environment_failure`
  for dependency resolution, network, JDK, Docker for Testcontainers, memory and timeouts; `failed`
  otherwise. Only `failed` tasks give the model an excerpt (compiler errors, failed tests, lint
  issues, Gradle's "What went wrong"); environment failures are status lines marked as saying
  nothing about the code, and terminal warnings.
- Pull requests from forks need a confirmation before build scripts run; a non-interactive run
  needs `--yes`, otherwise the checks are skipped with a warning.
- Gradle gets a minimal environment without the tool's secrets. Mounted files, including
  `.env`, stay readable to build scripts; this is documented rather than prevented.
- ventra services have no detekt or ktlint plugins today, so those tasks end as `skipped`. Most
  services use Testcontainers, and the private Nexus is reachable only from the corporate network.

## A10. GitHub comment (Stage 8)

- One comment per pull request, updated by later reviews, found by the marker
  `<!-- pr-reviewer: owner/name#123 -->` among the comments of the authenticated user;
  `<!-- pr-reviewer-revision: <head_sha> -->` records the reviewed revision.
- `gh api` is used instead of `gh pr comment` from the specification, because only the API can
  update an existing comment: `gh api repos/{owner}/{name}/issues/{number}/comments --paginate`
  to find it, then `--method PATCH` or `--method POST` with the body on standard input, so the
  review text never becomes a command line argument or a temporary file.
- The comment is printed and confirmed before publishing; `--yes` confirms in advance, and a
  non-interactive run without it publishes nothing. Approving, requesting changes and merging are
  not implemented at all.
- The comment repeats the sections of `review.md` without its header and is cut to the GitHub
  limit of 65,000 characters with a note pointing at `review.md`.

## A11. Docker

- The tool is distributed as a Docker image (`python:3.12-slim-bookworm` with `git` and `gh`),
  so nothing but Docker is installed on the host. `bin/pr-reviewer` is the host entry point.
- Mounts: the current directory at `/workspace` read-only; `$PR_REVIEWER_HOME` at `/data`
  (`.env`, reports); the named volume `pr-reviewer-cache` at `/cache` (partial clones; a named
  volume is used because Git on a macOS bind mount is slow); the skills directory read-only at
  the same absolute path. The wrapper finds the skills directory in `--skills-dir`, `$SKILLS_DIR`
  or `.env`, expands `~` and relative paths, and passes the absolute path as `SKILLS_DIR`.
- The macOS keychain is not reachable from the container. Unless `.env` sets `GITHUB_TOKEN`,
  the wrapper passes the token of the host `gh` login through the `GITHUB_TOKEN` variable.
- Gradle checks use the `checks` image target: the runtime plus Temurin JDK 17, 21 and 25 in
  `/usr/lib/jvm`, downloaded in a separate build stage so that code changes do not download them
  again. The Gradle daemon runs on JDK 21, which Gradle 8.5 to 9.x supports; the other JDKs are
  passed as toolchains with auto-download disabled.
- For checks the wrapper adds the `pr-reviewer-gradle` volume as Gradle user home, the host
  `~/.gradle/caches` as a read-only dependency cache (`GRADLE_RO_DEP_CACHE`, disabled with
  `GRADLE_HOST_CACHE=false`), and, only with `CHECKS_DOCKER=true`, the Docker socket with
  `--group-add 0` and `TESTCONTAINERS_HOST_OVERRIDE=host.docker.internal`.

## A12. Working minimum of Stages 3-6

Stages 3-6 were implemented in one pass so that real pull requests can be reviewed early; the
hardening items of Stage 9 still apply.

- Model selection: `CURSOR_MODEL` is a model id and `CURSOR_MODEL_PARAMS` holds its parameters
  (`reasoning=extra-high`, `thinking=true,effort=xhigh`). Cursor rejects ids such as
  `gpt-5.3-codex-xhigh`. `doctor` checks names, values and that a variant with the combination
  exists.
- LLM interface: instead of `review(system_prompt, user_prompt, schema)`, `LlmClient` opens a
  conversation. JSON parsing, validation and the retry are provider-independent and live in
  `reviewer.py`; the retry sends only the correction message in the same conversation. The system
  prompt is the first part of the single message.
- Prompts and the schema are package resources (`src/ru/kruasanich/pr_reviewer/prompts`,
  `schemas`), so they are part of the Docker image. `review-rules.md` gives the section 12 rules
  stable ids (ARCH-1, KT-2, ...) and yields to skills on conflict.
- The prompt marks the pull request description and code as untrusted data and tells the model it
  has no tools.
- Full files are read from the cache clone at the head commit. Missing blobs are found by walking
  the head tree with `rev-list --missing=print` and fetched in one request; reading them one by one
  took 29 s for 22 files of `fns-service#313`, the batch takes under 2 s.
- Masking is line-preserving, so diff line numbers stay valid: known token formats,
  `Authorization` headers, private key blocks, quoted literals assigned to secret-like names in any
  file, and unquoted values in configuration files. Placeholders such as `${DB_PASSWORD}` stay.
- Unknown keys in the model answer are ignored instead of failing validation.
- Findings are kept within 3 lines of a changed hunk. Lines of deleted files are not checked.
  Kept findings are sorted by severity and renumbered.
- The verdict is recomputed from kept findings; the model verdict is stored as `model_verdict`.
- An empty diff does not call the model.

## A13. Stage 9: hardening

- `pr-reviewer publish <pr>` publishes the saved `review.json` as the comment, so that a review
  can be read first and published later without a second model call.
- `VERIFY_FINDINGS` (default on) reads the pull request a second time. It was one more message in
  the same conversation until A21 moved it into a conversation of its own. Withdrawn findings are
  reported as discarded with the reason, so nothing disappears silently. An unusable answer, or a
  failure of the call that carries it, keeps the first review.
- The system prompt forbids reporting a risk that the pull request already documents together with
  its handling, unless the handling does not work. Seen on `ventrago/fns-service#313`, where the
  first review repeated a risk the author had described in `docs/`.
- Calls that fail with a rate limit or a network error are repeated (`RETRY_ATTEMPTS`,
  `RETRY_DELAY_SECONDS`): `gh` calls, comment publishing and Cursor requests. Other failures are
  reported at once.
- Coverage warnings became data (`ContextWarning` with a code and parameters), so the report and
  the comment show them in `REVIEW_LANGUAGE` while the terminal keeps English.
- Repository names are lower-cased for cache and report paths and for the comment marker: a link
  with `DAP-Server` and one with `dap-server` are the same repository, and used to produce two
  cache clones, two report directories and two markers.
- `raw-response.txt` numbers the answers (`----- answer 1 -----`), because a review can now have
  up to three: the review, a retry after invalid JSON, and the re-check.

## A14. Stage 10: comments on the lines

- `--publish-inline` posts one review (`POST /repos/{owner}/{name}/pulls/{number}/reviews`) with a
  comment per finding. The event is `REVIEW_EVENT` (`--event`): a comment by default,
  `request-changes`, `approve`, or `auto`, which takes the event from the verdict but never
  approves; only an explicit `--event approve` approves. Merging stays unimplemented.
- GitHub takes a comment only on a line of the diff, so a finding is snapped to the nearest added
  or context line of its file; a range is kept only when both ends are in the same hunk. A file
  without such lines (deleted, binary) keeps its finding in the body of the review.
- A review cannot be edited, so repetition is avoided instead: every comment starts with
  `<!-- pr-reviewer: owner/name#number <head sha> path:line -->`, the existing review comments of
  the authenticated user are read first, and comments already there are skipped. When nothing is
  left to post, no review is created.
- `pr-reviewer publish <pr> --inline` does the same from the saved `review.json` and `diff.patch`.

## A15. Follow-up round

Beyond the specification: a review that cannot be re-checked leaves the whole second round by hand.

- `pr-reviewer recheck <pr>` compares the saved `review.json` with the current head. It reads the
  earlier findings, the files at the new head and only the diff between the two revisions.
- Every earlier finding gets a state (`fixed`, `partial`, `open`) with evidence from the code. An
  unanswered finding stays open, so a short answer of the model cannot close a thread silently.
- New findings are normalized against the diff of the new commits, which keeps a pre-existing issue
  from arriving as "introduced by the fix". They are numbered N1, N2 to separate them from the
  earlier F1, F2.
- An unchanged head stops the run before the model is called.
- `recheck --publish` carries the round back: a reply in the thread of every fixed finding, then
  resolving it, then one review with what is still open and what the fix introduced. Threads are
  matched by the marker of the comment of this tool at the previous revision, read through the
  GraphQL API (`reviewThreads`), which is the only API that exposes them. Replying before resolving
  makes a repeated run harmless, because a resolved thread is skipped.
- The verdict of the round follows the findings that remain: an open blocker or high finding keeps
  `--event auto` at `request-changes`.

## A16. Code quality

- The author's `kotlin-clean-code` skill applies in its language-independent parts: one
  responsibility per module and function, few collaborators, immutability (frozen dataclasses,
  tuples), types instead of flags and strings, no duplication, no comments that restate the code.
- Quality gates run in the `test` image and fail its run: `ruff check` (including cyclomatic
  complexity 8, argument and branch limits, bugbear, pytest style), `ruff format --check`,
  `mypy --strict`, then `pytest`.
- Structure: `cli` (options and exit codes only), `console` (all terminal output), `pipeline`
  (the workflow), and focused modules below it. Prompt wording lives in `prompts/` resources.
- Expected failures derive from `ReviewerError`; the CLI maps them to exit codes in one place.

## A17. Reading the repository

- `EXPLORE_REPOSITORY` (default on) gives the agent the built-in tools `read`, `grep`, `glob` and
  `ls` over a worktree of the head commit, created by the same `GitCache.worktree` the Gradle
  checks use and removed afterwards.
- The allowed list is passed as `tools`, and writing, editing, shell and network tools are named in
  `disallowed_tools` as well: a deny wins, whatever a tool name comes to mean in a later SDK.
  Cursor validates the names and lists the valid ones on an unknown name.
- Without the setting the agent keeps `tools=[]` and an empty temporary workspace, as before.
- Motivation: on `ventrago/DAP-Server#7709` two of the three defects needed files the diff does not
  contain, and a run without tools could not reach them.
- The price is the conversation: every tool call resends it. Measured on `ventrago/fns-service#328`
  with grok-4.6: 504 s and 1,175,125 input tokens against 324 s and 130,101 without tools. The
  output is of the same size; it is the input that multiplies.

## A18. Deferred beyond the MVP

- Nothing outstanding from the original list; the verification pass landed in Stage 9 (A13).

## A19. Recall over precision

Measured over ten runs on real pull requests: when the tool reported a finding it was a good one,
but the three most expensive runs (944k, 972k and 3.3M input tokens) reported nothing at all and
approved pull requests that carried defects a human found. Three mechanisms were spending the
budget and discarding the answer, and all three are gone.

- The system prompt ended with "You work without tools", emitted unconditionally right before the
  exploration section that grants `read`, `grep`, `glob` and `ls`. The paragraph is now its own
  resource and the two are mutually exclusive. The follow-up round gets the section too; it had a
  worktree all along and was told it had none.
- Findings outside the changed files, or more than three lines from a hunk, were discarded - which
  is where a caller, a stale branch on a new enum value or a missing migration lives, and exactly
  the work `exploration.md` asks for. They are kept and reported in the body of the review, and
  the verdict follows every kept finding, so a dropped blocker can no longer read as an approval.
- `MIN_CONFIDENCE` was stated in the prompt, and across ten runs no finding ever came in below it.
  The number is no longer disclosed and the default is 0.5.

Anchoring is bounded to ten lines, since without the location filters a finding far from any hunk
would otherwise be snapped to one. Beyond that it stays unanchored, and a comment that did move
prints the line the finding names.

## A20. Calls that must not be repeated

`RETRY_ATTEMPTS` covered every GitHub call, including the ones that create something. A rate limit
means GitHub refused the call before it took effect, so repeating it is safe; a timeout or a
network error means the answer was lost, not the request. Creating a review, a comment or a reply
in a thread is now repeated only after a refusal. Reads and idempotent calls are unchanged.

The re-check compares the revision the reader saw with the one now, which is `git diff old..new`.
It used three dots, which answers from the merge base: after a rebase the whole pull request and
everything the rebase pulled in arrived as "the new commits". A rewritten branch is detected and
reported to the user and to the model, because even a two-dot diff still carries the base branch.

## A21. The second reading is independent

The re-check of A13 asked the same conversation to defend what it had just argued, with its own
justification still in the transcript. That measures self-consistency, and the numbers say so:
over ten runs exactly one finding was ever withdrawn, at the price of a call each time.

It now happens in a new conversation, given the findings of the first reading and not the
reasoning behind them. The second reading keeps what it can defend, drops what it cannot, and adds
what the first missed; findings within ten lines of each other in the same file are one finding,
and the second wording wins because it was written against the code rather than against an
argument. The summary and `model_verdict` stay those of the first reading, which looked at the
whole change rather than at a list.

Silence is checked the same way, which is the point: a review that found nothing is making a claim
about the code like any other, and the runs that cost the most and reported nothing are the ones
that missed real defects (A19). This is not more expensive than the old re-check, which resent the
whole accumulated conversation including the answer it was judging.

## A22. What people have already said

The review threads of a pull request were read only to publish into them. The model never saw
them, so it re-raised what a person had already raised, and never saw the answer.

- The review context carries the open threads: where they hang, who wrote what, each comment cut
  to 600 characters. They are untrusted data like the description. The prompt asks the model not
  to repeat a live thread, to answer an explanation it disagrees with rather than go quiet, and
  not to turn an unanswered question into a defect. A pull request with no open threads adds
  nothing to the prompt.
- Threads that cannot be read do not fail the review; it runs without them and says so.
- The follow-up round no longer resolves a thread somebody has replied in. It answers, and leaves
  it open: resolving would close a conversation this tool is one side of, where the reply may say
  the behaviour is intentional or ask something nobody has answered. The terminal names those
  threads. Only the account this tool runs as counts as itself, so its own earlier replies do not
  make a thread a conversation.
- The GraphQL query reads up to 20 comments per thread with their authors, and `viewer { login }`
  in the same request, so knowing who we are costs no extra call.

## A23. The other side of the same task

Cross-repository changes are where the expensive defects live, and the tool read one side of them.
Both halves of `ventrago/fns-service#330` and `ventrago/DAP-Server#7728` were reviewed separately
and both were approved.

- `--paired <number or URL>`, repeatable, loads another pull request and puts its diff in the
  context with a section asking for the pair rather than the two halves: the wire contract on both
  sides, a rule both sides implement, the deployment order in both directions, migration numbers
  and shared model artefacts.
- Budget: the diff under review takes its share first, the paired diffs share what is left equally
  up to `MAX_DIFF_CHARS` each, and the full files take the rest. A contract read on one side only
  is worth less than a third full file.
- Links to pull requests in the description are parsed and reported in the terminal as a
  suggestion. They are never followed on their own: the description is untrusted data, and
  fetching what it names would be a cost the run did not ask for.
- `Surroundings` groups what the review knows besides the change itself - checks, threads, paired
  pull requests - because `build_context` had reached the argument limit, which is the signal that
  these belong together.

## A24. A large change costs more calls, not less review

A pull request that did not fit the budget was cut down to it: the diff was shortened and whole
files were left out, so the larger the change the less of it was reviewed, and the warning about
it was the only trace.

- `build_contexts` returns one prompt when everything fits, and otherwise splits the changed files
  into groups that each fit, one prompt per group. The groups keep the order of the diff. A single
  file larger than the budget gets a group of its own and is still shortened there, but it no
  longer takes the rest of the change down with it.
- Each part carries the full instructions, skills, threads and paired diffs: that repetition is
  the price of the split, and it is smaller than the alternative of not reading half the change.
- The prompt says which part it is and that the rest is real and being read separately, so that a
  caller, a test or a migration in another part is not reported as missing.
- The parts are read in separate conversations and their findings are put together; the second
  opinion (A21) runs per part, against the files that part carries. A run of N parts costs 2N
  calls where a run that fits costs two.
- Reports: `context.txt` for a change that fits, `context-1.txt`, `context-2.txt` for a split one.
  Coverage warnings are collected from every part.

Not done here: fanning out by review dimension, one call per topic over the same code. That is a
bet on recall at N times the tokens, and it should be made when the evaluation set (A19) can
measure whether it pays.
