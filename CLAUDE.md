# pr-reviewer

Local CLI that reviews GitHub pull requests in Kotlin and Spring Boot repositories with an LLM
through the Cursor SDK. Python 3.12, Typer, Pydantic, python-dotenv, `gh`.

- Requirements: `docs/specification.md` plus `SPEC-ADDENDUM.md`, which wins on conflict.
- The project is implemented stage by stage; stop after each stage and wait for confirmation.
- All text inside project files is English. Review output is in `REVIEW_LANGUAGE` (Russian).
- Package: `src/ru/kruasanich/pr_reviewer` (namespace packages, no `__init__.py` in `ru` and `kruasanich`).

## Commands

The author runs everything in Docker; do not install tools on the host.

```bash
docker build --target test -t pr-reviewer:test . && docker run --rm pr-reviewer:test
docker build --target runtime -t pr-reviewer .
bin/pr-reviewer doctor          # from the reviewed repository
```

## Structure

- `cli.py` options and exit codes; `console.py` terminal output; `pipeline.py` the workflow.
- Pull request: `targets`, `github_client`, `git_cache`, `diff`, `pull_requests`.
- Context: `file_selection`, `masking`, `prompt_sections` (+ `prompts/`), `context_builder`, `skills`.
- Checks: `checks` (runs Gradle), `gradle_output` (interprets it).
- Model: `llm/` (Cursor SDK), `reviewer` (parsing, normalization), `report` (files, Markdown).
- Publishing: `comments` (one comment, one review with comments on lines), `threads` (review
  threads through GraphQL: reply, resolve).
- Second round: `follow_up` (the state of every earlier finding against the new commits).

## Rules

- Follow the language-independent parts of `kotlin-clean-code`: SRP, few collaborators, immutability,
  types over flags, no duplication, small functions. `ruff`, `ruff format`, `mypy --strict` and
  `pytest` must pass (`docker run --rm pr-reviewer:test` runs all of them).

- Never export `.env` values to `os.environ`; never print secrets.
- Subprocesses: argument lists only (no shell), always with a timeout, via `process.run_command`.
- Never publish to GitHub without the explicit flag and confirmation.
