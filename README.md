# pr-reviewer

A local command line tool that reviews GitHub pull requests in Kotlin and Spring Boot
repositories with an LLM (through the Cursor SDK or any OpenAI-compatible API) and saves the result as JSON and Markdown
reports. Nothing is published to GitHub unless explicitly requested.

The [specification](docs/specification.md) is extended by [SPEC-ADDENDUM.md](SPEC-ADDENDUM.md);
where they conflict, the addendum wins.

## Status

All ten stages of the specification: configuration, Docker images, `pr-reviewer doctor`, pull
request collection, context building (`pr-reviewer context`), the model review
(`pr-reviewer review`) with JSON and Markdown reports, local Gradle checks (`--run-checks`),
one GitHub comment (`--publish-comment`) and comments on the lines (`--publish-inline`).

Beyond them: the model reads the repository while it reviews (`EXPLORE_REPOSITORY`), the event
of a published review is a choice (`--event`), and a second round re-checks an earlier review
against the commits that followed it (`pr-reviewer recheck`).

## Requirements

- Docker (Docker Desktop on macOS)
- A Cursor API key (user or service account key; team admin keys are not supported by the SDK)
- GitHub access: either a logged-in host `gh` or `GITHUB_TOKEN` in `.env`

Python, Git, GitHub CLI and the Cursor SDK live inside the image.

## Quick start

```bash
git clone <repository>
cd pr-reviewer

docker build --target runtime -t pr-reviewer .
docker build --target checks -t pr-reviewer:checks .   # only for --run-checks: adds JDK 17, 21 and 25

mkdir -p ~/.pr-reviewer
cp .env.example ~/.pr-reviewer/.env
chmod 600 ~/.pr-reviewer/.env
```

Edit `~/.pr-reviewer/.env`: set `CURSOR_API_KEY` and point `SKILLS_DIR` at the review skills,
for example:

```bash
SKILLS_DIR=~/IdeaProjects/work/ventra/.claude/skills
SKILLS=pr-review,kotlin-clean-code,kotlin-microservices,integration-service-review,refactoring-and-patterns
```

Make the wrapper available on `PATH`, for example:

```bash
ln -s "$PWD/bin/pr-reviewer" /usr/local/bin/pr-reviewer
```

Configuration check (run it from the repository you are going to review):

```bash
cd /path/to/kotlin-service
pr-reviewer doctor
```

If `CURSOR_MODEL` is empty or unknown, `doctor` prints the models available to your key.

## How the container runs

`bin/pr-reviewer` runs `docker run --rm` with:

| Host | Container | Access |
|---|---|---|
| current directory | `/workspace` | read-only, the reviewed repository |
| `$PR_REVIEWER_HOME` (default `~/.pr-reviewer`) | `/data` | `.env` and reports |
| named volume `pr-reviewer-cache` | `/cache` | partial clones of reviewed repositories |
| skills directory (`--skills-dir`, `$SKILLS_DIR` or `SKILLS_DIR` in `.env`) | the same absolute path | read-only |
| `GITHUB_TOKEN`, or the token from `gh auth token` | `GITHUB_TOKEN` variable | only when `.env` does not set it |

Paths printed by the tool are container paths: `/data/.env` is `~/.pr-reviewer/.env`.
Inside the container, `--env-file` must point to a file under `/data`.

The wrapper resolves the skills directory on the host (`~` and relative paths included), mounts
it, and passes the absolute path to the container. A directory that does not exist is not
mounted, so Docker does not create it; the tool reports the error. Symbolic links inside the
skills directory that point outside it are not reachable from the container.

With `--run-checks` (or `RUN_LOCAL_CHECKS=true`) the wrapper uses the `pr-reviewer:checks` image
and adds:

| Host | Container | When |
|---|---|---|
| named volume `pr-reviewer-gradle` | `/gradle` (Gradle user home) | always |
| `~/.gradle/caches` | `/gradle-host-cache`, read-only dependency cache | unless `GRADLE_HOST_CACHE=false` |
| `/var/run/docker.sock` | the same path, for Testcontainers | only with `CHECKS_DOCKER=true` |

Wrapper variables: `PR_REVIEWER_IMAGE` (default `pr-reviewer:latest`), `PR_REVIEWER_CHECKS_IMAGE`
(default `pr-reviewer:checks`), `PR_REVIEWER_HOME`, `GRADLE_HOST_CACHE`, `CHECKS_DOCKER`.

## Configuration

Settings are read from a dotenv file and from environment variables; environment variables win.

The dotenv file is looked up in this order:

1. `--env-file <path>`
2. `$PR_REVIEWER_ENV_FILE`
3. `$PR_REVIEWER_HOME/.env`

A `.env` file in the working directory is never read, because the tool runs inside the
reviewed repository. Values from the dotenv file are not exported to the process environment,
and secret variables are removed from it after loading.

| Variable | Default | Meaning |
|---|---|---|
| `LLM_PROVIDER` | `cursor` | `cursor` (Cursor SDK) or `openai` (an OpenAI-compatible chat completions API) |
| `CURSOR_API_KEY` | none | Cursor API key, required with `cursor` |
| `CURSOR_MODEL` | none | Model id, required with `cursor` |
| `CURSOR_MODEL_PARAMS` | none | Model parameters, `name=value` separated by commas, such as `reasoning=extra-high` |
| `OPENAI_BASE_URL` | none | API address with `openai`, such as `https://foundation-models.api.cloud.ru/v1` |
| `OPENAI_API_KEY` | none | Bearer key of that API, required with `openai` |
| `OPENAI_MODEL` | none | Main model id, required with `openai` |
| `OPENAI_FALLBACK_MODELS` | none | Models tried in order when the main one is unavailable, separated by commas |
| `OPENAI_MODEL_PARAMS` | none | Extra request fields, `name=value` separated by commas, such as `reasoning_effort=high`; a value that parses as JSON is sent as JSON |
| `OPENAI_MAX_TOOL_ROUNDS` | `40` | Rounds of tool calls in one answer; after them the model is asked to answer without tools |
| `GITHUB_HOST` | `github.com` | GitHub host |
| `GITHUB_TOKEN` | none | GitHub token; without it the stored `gh` login is used |
| `REVIEW_LANGUAGE` | `Russian` | Language of review texts, report headings and the GitHub comment (`English` or `Russian`) |
| `MIN_CONFIDENCE` | `0.50` | Findings the model itself rates below this are dropped; it is not told the number |
| `MAX_DIFF_CHARS` | `120000` | Diff size sent to the model |
| `MAX_CONTEXT_CHARS` | `180000` | Total context size sent to the model |
| `VERIFY_FINDINGS` | `true` | Read the pull request a second time in a new conversation; one more call per review |
| `EXPLORE_REPOSITORY` | `true` | Let the model read the repository at the head commit with `read`, `grep`, `glob` and `ls` |
| `REVIEW_EVENT` | `comment` | How a review on the lines is submitted: `comment`, `request-changes`, `approve` or `auto` |
| `RETRY_ATTEMPTS` | `3` | Attempts for calls that hit a rate limit or a network error |
| `RETRY_DELAY_SECONDS` | `5` | Pause between those attempts |
| `RUN_LOCAL_CHECKS` | `false` | Run Gradle checks without `--run-checks` |
| `CHECK_TASKS` | `check,detekt,ktlintCheck` | Gradle tasks, run one by one |
| `CHECK_TIMEOUT_SECONDS` | `1800` | Timeout of one Gradle task |
| `GRADLE_OFFLINE` | `false` | Run Gradle with `--offline` (dependencies only from caches) |
| `LLM_TIMEOUT_SECONDS` | `600` | Timeout of one model call |
| `COMMAND_TIMEOUT_SECONDS` | `60` | Timeout of `git`, `gh` and Cursor API calls |
| `FETCH_TIMEOUT_SECONDS` | `300` | Timeout of fetching a repository into the cache |
| `REPOSITORY_PATH` | `.` | Local checkout used to detect the repository |
| `REPORTS_DIR` | `reports` | Report directory, relative to `PR_REVIEWER_HOME` |
| `CACHE_DIR` | `cache` | Partial clones, relative to `PR_REVIEWER_HOME`; `/cache` in Docker |
| `SKILLS_DIR` | none | Directory with review skills: `<name>/SKILL.md` with YAML frontmatter |
| `SKILLS` | all | Comma-separated skill names to use, in this order |

Command line options win over environment variables, which win over `.env`.

## Commands

| Command | Description |
|---|---|
| `pr-reviewer doctor [--skills-dir DIR] [--skill NAME]... [--model ID] [--model-param NAME=VALUE]... [--run-checks]` | Check Python, Git, GitHub CLI and its authentication, the `.env` file, the Cursor key and model, the skills, the current repository and `./gradlew`; with `--run-checks` also the JDKs and the Docker socket |
| `pr-reviewer context <number or URL> [options]` | Build the review context without calling the LLM |
| `pr-reviewer review <number or URL> [options] [--paired PR]... ` | Review the pull request with the LLM and save the reports; nothing is published |
| `pr-reviewer recheck <number or URL> [options] [--publish] [--event EVENT]` | Re-check the saved review against the commits pushed since it; with `--publish`, answer and resolve the threads of fixed findings |
| `pr-reviewer publish <number or URL> [--repo] [--yes] [--inline] [--event EVENT]` | Publish the review saved by an earlier run, without asking the model again |
| `pr-reviewer eval [--cases FILE] [--review] [--model ID] [--yes]` | Score the saved reviews against pull requests whose defects are known; with `--review`, review them again first |

`context` and `review` options:

| Option | Overrides |
|---|---|
| `--repo owner/name` | repository detection |
| `--skills-dir DIR` | `SKILLS_DIR` |
| `--skill NAME` (repeatable) | `SKILLS` |
| `--max-diff-chars N` | `MAX_DIFF_CHARS` |
| `--max-context-chars N` | `MAX_CONTEXT_CHARS` |
| `--paired <number or URL>` (repeatable) | adds the diff of a pull request of the same task |
| `--model ID` (`review` only) | `CURSOR_MODEL` or `OPENAI_MODEL`, by `LLM_PROVIDER` |
| `--model-param NAME=VALUE` (`review` only, repeatable) | `CURSOR_MODEL_PARAMS` or `OPENAI_MODEL_PARAMS` |
| `--run-checks` | `RUN_LOCAL_CHECKS` |
| `--check-task TASK` (repeatable) | `CHECK_TASKS` |
| `--publish-comment` (`review` only) | publishes the review as one GitHub comment |
| `--publish-inline` (`review` only) | publishes the findings as comments on the lines |
| `--event comment\|request-changes\|approve\|auto` | `REVIEW_EVENT` |
| `--no-verify` (`review` only) | `VERIFY_FINDINGS` |
| `--yes` | answers yes to confirmations: fork build scripts, publishing |

Reasoning effort, thinking, context size and fast mode are model parameters in Cursor, not parts
of the model id: use `CURSOR_MODEL=gpt-5.3-codex` with `CURSOR_MODEL_PARAMS=reasoning=extra-high`,
not `gpt-5.3-codex-xhigh`. `doctor` validates the parameters against the model's variants and
lists them. Parameters belong to one model: `--model` alone keeps `CURSOR_MODEL_PARAMS` of the
default model, and a model that has no such parameter fails the run. Pass the parameters of the
other model with `--model-param`, for example
`--model grok-4.7 --model-param reasoning_effort=xhigh --model-param context=500k`. A failed run
is reported with the code and the message Cursor gave.

Example: `pr-reviewer context 592 --skill pr-review --skill kotlin-clean-code --max-diff-chars 300000`.

The pull request is given as `123`, `#123` or a URL such as
`https://github.com/owner/name/pull/123`. For a number, the repository comes from `--repo` or
from the `origin` remote of the current directory.

Both commands write to `reports/<owner>/<name>/pr-<number>/` (readable by the owner only):

| File | Content |
|---|---|
| `metadata.json` | Pull request and changed files: status, rename source, binary flag, line counts |
| `diff.patch` | The complete diff |
| `context.txt` | The exact prompt sent to the model |
| `validation.txt` | Local check results, or a note that they were not run |
| `gradle-check.txt`, `detekt.txt`, `ktlint.txt`, `gradle-<task>.txt` | With `--run-checks`: full Gradle output of each task |
| `raw-response.txt` | `review` only: the model answers, including a retry |
| `review.json` | `review` only: the normalized review |
| `review.md` | `review` only: the review for reading |
| `follow-up-context.txt`, `follow-up-response.txt` | `recheck` only: the prompt of the re-check and the answers |
| `follow-up.json`, `follow-up.md` | `recheck` only: the state of every earlier finding and the new findings |

### How the context is built

The prompt contains, in this order: the system prompt, pull request metadata, review rules
(built-in baseline rules and the selected skills), validation results, the changed files list,
full files at the head revision, the diff with new-file line numbers, and output requirements.

- Full files are read at the head commit from the cache clone. Deleted, binary, generated and
  build files, files that may contain secrets (`.env`, keys, certificates, credentials) and
  unsupported types are left out. `AGENTS.md`, `CODE_REVIEW.md` and `CLAUDE.md` at the repository
  root are added when they exist.
- Secret-like values (tokens, passwords, keys, `Authorization` headers) are masked in the diff and
  in files; the number of masked values is reported.
- The diff gets up to `MAX_DIFF_CHARS` first; full files fill the rest of `MAX_CONTEXT_CHARS` by
  kind: main sources, migrations, configuration, build files, tests, repository guides,
  documentation. Whatever does not fit is listed in the prompt and in the terminal.
- When the instructions and skills alone exceed `MAX_CONTEXT_CHARS`, the command fails with a hint
  to raise the limit or select fewer skills.

### Local Gradle checks

With `--run-checks`, each task of `CHECK_TASKS` runs with `./gradlew <task> --continue` in a temporary
worktree of the cache clone at the head commit; the reviewed checkout is not touched. Each task
gets one status:

| Status | Meaning | In the prompt |
|---|---|---|
| `passed` | exit code 0 | status line |
| `failed` | compilation, test or lint failure | status line and an excerpt: compiler errors, failed tests, lint issues, "What went wrong" |
| `environment_failure` | dependency resolution, network, JDK, Docker for Testcontainers, memory, timeout | status line saying it says nothing about the code |
| `skipped` | the task does not exist in the project, or there is no Gradle wrapper | status line |

Environment failures are also shown as warnings with the log file name. The model is told not to
repeat issues that detekt or ktlint already report.

Security:

- Build scripts of the pull request are executed. For a pull request from a fork the tool asks
  for confirmation; a non-interactive run needs `--yes`, otherwise the checks are skipped.
- Gradle gets a minimal environment (`PATH`, `HOME`, `JAVA_HOME`, Gradle and Testcontainers
  variables) without `CURSOR_API_KEY` or `GITHUB_TOKEN`. Files mounted into the container,
  including `~/.pr-reviewer/.env`, are still readable by build scripts.
- `CHECKS_DOCKER=true` gives the container, and the build scripts, control over Docker.

Requirements and limits:

- The `pr-reviewer:checks` image provides JDK 17, 21 and 25 as Gradle toolchains; the Gradle
  daemon runs on 21 (Gradle 8.5 to 9.x).
- Private artifact repositories (such as a corporate Nexus) must be reachable from Docker, or the
  dependencies must be in `~/.gradle/caches` (add `GRADLE_OFFLINE=true` when the repository is not
  reachable at all).
- Kotlin builds with tests need more memory than the Docker Desktop default of 4 GB.
- Without `CHECKS_DOCKER=true`, tests that use Testcontainers end as environment failures.

### The GitHub comment

`pr-reviewer review <pr> --publish-comment` prints the comment, asks for a confirmation and only
then publishes it. `pr-reviewer publish <pr>` does the same with the review saved by an earlier
run, so a review can be read first and published later without paying for a second model call. Without the flag nothing leaves the machine. A non-interactive run needs
`--yes`, otherwise nothing is published. The tool never approves a pull request, never requests
changes and never merges.

The comment carries two markers:

```
<!-- pr-reviewer: owner/name#123 -->
<!-- pr-reviewer-revision: <head sha> -->
```

A later review of the same pull request finds the comment by the first marker among the comments
of the authenticated user and updates it, so there is one comment per pull request; the second
marker records the reviewed revision. Comments longer than the GitHub limit are cut with a note
that the full review is in `review.md`.

### Comments on the lines

`--publish-inline` (or `pr-reviewer publish <pr> --inline`) posts one review with a comment on the
line of every finding.

- How the review is submitted is `--event`, or `REVIEW_EVENT` for every run. `comment` (the
  default) leaves the merge alone; `request-changes` blocks it and overrides earlier approvals;
  `approve` approves. `auto` follows the verdict of the review: it requests changes when the
  verdict does, and comments otherwise, but it never approves by itself. Approving stays an
  explicit decision, because a model verdict is not a reason to approve someone's work.
- The confirmation question names the consequence, so the event is never a surprise; `--yes`
  answers it in advance.
- GitHub accepts a comment only on a line the diff shows, so a finding pointing a few lines beside
  one is moved to the nearest added or context line of the same file. A range is kept only inside
  one hunk.
- A finding whose file has no lines in the diff (a deleted or binary file) stays in the text of the
  review, with its file and line.
- Every comment carries a marker with the revision, the file and the line. A second run of the same
  revision skips the comments that are already there, so repeating a review does not repeat the
  threads.

### The other side of the same task

Cross-repository changes are where the expensive defects live, because each side is sensible on its
own. `--paired <number or URL>` (repeatable) adds the diff of another pull request to the context,
with a section asking for the pair rather than the two halves: the wire contract on both sides, a
rule both sides implement, the deployment order in both directions, migration numbers.

The paired diffs are budgeted after the diff under review and before the full files, sharing what
is left equally, so one large pull request cannot starve the others.

Links to other pull requests in the description are reported in the terminal as a suggestion, never
followed on their own: the description is untrusted, and fetching what it names would be a cost the
run did not ask for.

### What people have already said

The open review threads of the pull request go into the context: where they hang, who wrote what,
each comment cut to 600 characters, marked untrusted like the description. The prompt asks the
model not to repeat a live thread, to answer an explanation it disagrees with instead of going
quiet, and not to turn an unanswered question into a defect. Threads that cannot be read do not
fail the review; it runs without them and says so.

The follow-up round answers a thread somebody has replied in, but does not resolve it. Resolving
would close a conversation this tool is only one side of, where the reply may say the behaviour is
intentional or ask something nobody has answered yet. Those threads are named in the terminal.

### The follow-up round

When the author says "fixed", `pr-reviewer recheck <pr>` judges that claim against the code.

- The input is the `review.json` of the earlier run. Without one there is nothing to re-check.
- When the head of the pull request is still the revision of the saved review, the run stops and
  says so, and the model is not called: a reply without a commit changes nothing.
- The model sees the earlier findings, the files at the new head and the diff of the new commits
  only (`git diff <previous head>..<head>`), so a review of the whole pull request is not repeated.
- Every earlier finding comes back as `fixed`, `partial` or `open` with one line of evidence from
  the code. A finding the answer says nothing about stays open: silence does not close a thread.
- New findings are reported only for defects the new commits introduced, and they are checked
  against the diff of those commits, so a pre-existing issue cannot arrive as a new one.

With `--publish` (and a confirmation) the round is carried back to GitHub:

- Every fixed finding gets a reply in its own thread saying what was verified and at which
  revision, and the thread is then resolved. Only threads this tool opened are touched: they are
  found by the marker of the comment it left, so a thread of a colleague is never closed.
- A thread that was already resolved is left alone, which also makes a repeated run harmless.
- Findings that stay open keep their threads open and are listed in the follow-up review, together
  with what was closed and with the findings the new commits introduced.
- `--event auto` fits this round: it requests changes while a blocker or a high finding is open,
  comments while something smaller is, and leaves approving to a person.

### What the model may read

With `EXPLORE_REPOSITORY=true` (the default) the model reviews with the repository in front of it,
not only the prompt: the head commit is checked out into a throwaway worktree, and the agent gets
the read-only tools `read`, `grep`, `glob` and `ls` over it.

- This is what finds the defects that need a walk outside the diff: the caller of a changed method,
  the query that stops selecting a new status, the test that asserts the opposite.
- Writing, editing, running commands and the network stay denied, by an allowed list and a denied
  list at once. The reviewed code is untrusted input, and it is read in a temporary worktree, never
  in the checkout the tool was started from, which is mounted read-only anyway.
- The prompt says the repository is the source of truth when it disagrees with the files quoted in
  it, and that a finding that could not be confirmed this way does not belong in the review.
- It is not free: every tool call resends the conversation, so the input grows by roughly an
  order of magnitude and a review takes longer (on one 11-file pull request: 504 s and 1.18M
  input tokens against 324 s and 130K).
- `EXPLORE_REPOSITORY=false` restores the earlier behaviour: no tools at all, an empty workspace,
  one question and one answer.

With `LLM_PROVIDER=openai` the tool does the same walk itself, because a chat completions API has
no tools of its own. The model gets four functions over the worktree: `read_file` (with line
numbers, at most 2000 lines a call), `list_directory`, `find_files` (a glob over tracked files,
`git ls-files`) and `grep` (`git grep -E` over tracked text files).

- A path that leads out of the worktree, through `..`, an absolute path or a symbolic link, and any
  path inside `.git` is refused. `git` runs without a shell, with the pattern after `-e` and the
  path after `--`, and under `COMMAND_TIMEOUT_SECONDS`. One answer is cut at 60000 characters.
- After `OPENAI_MAX_TOOL_ROUNDS` rounds the model is asked to answer with what it has read, and the
  tools are withheld (`tool_choice: none`). The review is only ever the text of an answer.
- The model's reasoning is not sent back with the history, so a fallback model can take over in
  the middle of a conversation.

### Fallback models

With `LLM_PROVIDER=openai` a request goes to `OPENAI_MODEL` first. A rate limit (429), a server
error (5xx) and a lost connection are retried on the same model `RETRY_ATTEMPTS` times; after that,
and at once for an unknown model (404) or 408, the next model of `OPENAI_FALLBACK_MODELS` takes over
for the rest of the run. The report names the model that answered and why the main one was left.

- A rejected key (401, 403) and any other refusal (400: the context is too long, a wrong parameter)
  fail the review: the next model would be refused the same way.
- A request that ran past `LLM_TIMEOUT_SECONDS` is not repeated on any model: the answer may already
  be paid for, as with Cursor.

### How the review is checked

With `VERIFY_FINDINGS` (the default), the pull request is read a second time, in a **new
conversation** that is given the findings of the first reading and not the reasoning behind them.
Asking the same conversation to defend what it has just argued measures self-consistency rather
than correctness: over ten runs of the earlier design exactly one finding was ever withdrawn.

The second reading keeps what it can defend from the code, drops what it cannot, and may add what
the first missed. A finding the two report within ten lines of each other is one finding; the
second wording wins, because it was written against the code rather than against an argument.
Withdrawn findings stay in the report as discarded, with the reason.

Silence is checked the same way. A review that found nothing is making a claim about the code like
any other, and it is the expensive one to get wrong: the runs that cost the most and reported
nothing were the runs that missed real defects. The summary and `model_verdict` stay those of the
first reading, which looked at the whole change rather than at a list of findings.

The second reading costs one more call; `--no-verify` skips it. It is not more expensive than the
old re-check, which resent the whole accumulated conversation including the first answer.

The prompt also tells the model not to report a risk that the pull request itself already
describes together with the way it is handled, unless that handling does not work.

The model answers with JSON. An answer that is not valid review JSON is retried once in the same
conversation; after a second failure the answers are saved to `raw-response.txt` and the command
fails. Findings are dropped, with the reason recorded in `review.json` and `review.md`, when their
confidence is below `MIN_CONFIDENCE`, when the range is malformed, or when the file is binary.

Where a finding sits is not a reason to drop it. The review asks the model to follow a change into
its callers and into the code that branches on a changed type, and that work lands in files the
pull request does not touch; such a finding cannot carry a comment on a line, so it travels in the
body of the review instead. The verdict is recomputed from every kept finding: `request_changes`
for a blocker or high finding, `comment` for other findings, `approve` when none are left; the
model's own verdict is kept as `model_verdict`.

The command also warns when the pull request is not open, comes from a fork, or has an empty diff
(then the model is not called).

A pull request too large for one prompt is split by file into parts that each fit, one call per
part, instead of being shortened to the budget. Each part says which part it is, so that a caller
or a test in another part is not reported as missing, and its findings are joined with the rest.
The context of a split run is saved as `context-1.txt`, `context-2.txt` and so on.

When the diff is too large for the GitHub API (more than 300 files or 20,000 lines), it is built
with `git diff base...head` from a partial clone in `CACHE_DIR`. The first fetch of a repository
downloads its commit history without file contents (about a minute and 40 MB for a large
service); later runs reuse it.

Exit codes: `doctor` returns 1 when a check fails; `context` and `review` return 1 on GitHub,
input, context or model errors; all commands return 2 when the configuration is invalid (for
`review`, also when `CURSOR_API_KEY` or `CURSOR_MODEL` is missing).

### Measuring the reviews

A review tool cannot be improved by reading its own output: every change to a prompt reads like an
improvement, and the runs that need attention are the ones that reported nothing. `eval` scores the
saved reviews against pull requests whose defects somebody has already confirmed.

The cases live in `CASES_FILE` (`~/.pr-reviewer/cases.json` by default), outside this repository,
because they name real pull requests and real defects:

```json
{
  "cases": [
    {
      "url": "https://github.com/acme/billing-service/pull/592",
      "head_sha": "1dc874e2...",
      "marked": [
        {"id": "E1", "mark": "defect", "summary": "Повтор postIncome застревает в IN_PROGRESS",
         "file": "src/main/kotlin/PayoutService.kt", "start_line": 419},
        {"id": "N1", "mark": "noise", "summary": "Риск описан в PR и обработан",
         "file": "src/main/kotlin/PayoutService.kt", "start_line": 88}
      ]
    }
  ]
}
```

A mark is either a `defect`, which a run is expected to find, or `noise`, a finding somebody read
and rejected. `head_sha` pins the revision the marks were written against; a saved review of
another revision is reported as such instead of being scored. Lines are optional: without them the
mark matches anywhere in its file.

What is measured, and what is not. **Recall** is: a marked defect either appears in the review or
it does not. **Precision is not**, because a finding that matches nothing in the case is usually a
defect nobody wrote down yet, not a mistake. Those are printed as `new` for a person to read and
mark, and only a repeated `noise` is counted against the tool.

Matching is by place, not by meaning: same file, and line ranges within ten lines of each other,
with each reported finding used at most once. A review can point at the right line for the wrong
reason, so the report prints both texts of every pair and the score is evidence, not a verdict.

`eval` reads the reviews already on disk. `--review` runs each case again first, which costs a full
review per case and asks before starting.

## Tests

```bash
docker build --target test -t pr-reviewer:test .
docker run --rm pr-reviewer:test
```

Without Docker: `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/pytest`.
