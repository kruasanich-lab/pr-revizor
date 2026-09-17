# Technical Specification: Local Pull Request Review Agent

## Language Requirement

All generated project files must be written in English.

This includes:

- source code comments;
- README.md;
- prompt files;
- CLI help messages;
- error messages;
- configuration documentation;
- test descriptions;
- technical documentation.

Do not generate Russian text inside project files.

## 1. Project Goal

Build a local CLI tool for reviewing Pull Requests in Kotlin and Spring Boot repositories.

The tool must be manually executable on a developer laptop:

```bash
pr-reviewer review 123

where  123  is the Pull Request number.
The tool must:
1.	Retrieve Pull Request metadata from GitHub.
2.	Retrieve the diff between the base and head revisions.
3.	Collect additional context from changed Kotlin, Java, SQL, and YAML files.
4.	Load repository-specific review rules.
5.	Optionally run local Gradle checks.
6.	Send the prepared context to an LLM.
7.	Receive a structured JSON review result.
8.	Save the results to local files.
9.	Display a concise summary in the terminal.
10.	Publish a GitHub comment only when explicitly requested.
The first version must not modify source code, create commits, or merge Pull Requests.
2. Recommended Technology Stack
Use:
•	Python 3.12 or newer;
•	Typer or argparse for the CLI;
•	httpx or requests for HTTP;
•	python-dotenv for  .env  loading;
•	Pydantic for models and validation;
•	GitHub CLI ( gh ) for GitHub integration;
•	Ollama for local LLM inference;
•	an OpenAI-compatible API as an optional external LLM backend;
•	pytest for tests;
•	Markdown and JSON for reports.
Use this project structure:
pr-reviewer/
├── pyproject.toml
├── README.md
├── .env.example
├── .gitignore
├── src/
│   └── pr_reviewer/
│       ├── __init__.py
│       ├── cli.py
│       ├── config.py
│       ├── models.py
│       ├── github_client.py
│       ├── context_builder.py
│       ├── prompts.py
│       ├── llm/
│       │   ├── __init__.py
│       │   ├── base.py
│       │   ├── ollama_client.py
│       │   └── openai_client.py
│       ├── reviewer.py
│       ├── report.py
│       └── publisher.py
├── prompts/
│   ├── system.md
│   └── review-rules.md
├── schemas/
│   └── review.schema.json
├── tests/
└── reports/
    └── .gitkeep

3. CLI Commands
Implement the following commands.
Review by Pull Request number
pr-reviewer review 123

The command must:
•	retrieve Pull Request number  123 ;
•	build the review context;
•	call the configured LLM;
•	save the reports;
•	print a concise result;
•	never publish anything to GitHub by default.
Review by Pull Request URL
pr-reviewer review [https://github.com/owner/repository/pull/123](https://github.com/owner/repository/pull/123)

Extract:
•	owner;
•	repository;
•	Pull Request number.
Review and publish a general GitHub comment
pr-reviewer review 123 --publish-comment

Before publishing, display the comment and ask for confirmation:
The following comment will be published to GitHub:
...
Continue? [y/N]

Support:
--yes

to skip interactive confirmation.
Run local checks
pr-reviewer review 123 --run-checks

Optionally run:
./gradlew check
./gradlew detekt
./gradlew ktlintCheck

If a Gradle task does not exist, do not treat that as a fatal error. Save the result of every check separately.
Build context only
pr-reviewer context 123

Build the context without calling the LLM.
Check configuration
pr-reviewer doctor

Check:
•	Python version;
•	 git ;
•	 gh ;
•	GitHub authentication;
•	 .env ;
•	Ollama availability;
•	configured model;
•	OpenAI-compatible endpoint, if selected;
•	current repository;
•	 ./gradlew .
4. Environment Configuration
Create  .env.example :
# GitHub
GITHUB_TOKEN=
GITHUB_HOST=github.com

# LLM provider: ollama or openai
LLM_PROVIDER=ollama

# Ollama
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5-coder:14b

# OpenAI-compatible API, optional
OPENAI_API_KEY=
OPENAI_BASE_URL=[https://api.openai.com/v1](https://api.openai.com/v1)
OPENAI_MODEL=

# Review behaviour
MIN_CONFIDENCE=0.80
MAX_DIFF_CHARS=120000
MAX_CONTEXT_CHARS=180000
RUN_LOCAL_CHECKS=false
PUBLISH_BY_DEFAULT=false

# Repository
REPOSITORY_PATH=.
REPORTS_DIR=reports

The real  .env  file must be created locally and must never be committed.
Add to  .gitignore :
.env
.venv/
__pycache__/
.pytest_cache/
reports/*.json
reports/*.md

Never log or print:
•	GitHub tokens;
•	OpenAI API keys;
•	authorization headers;
•	 .env  contents;
•	private keys;
•	secret values.
If  LLM_PROVIDER=ollama , an OpenAI API key must not be required.
If  LLM_PROVIDER=openai , an OpenAI API key must be required.
5. GitHub Integration
Implement  github_client.py .
Prefer using GitHub CLI:
gh pr view 123 --json number,title,body,author,baseRefName,headRefName,baseRefOid,headRefOid,url,files

gh pr diff 123 --repo owner/repository

gh pr comment 123 --body-file review-comment.md

Support:
•	explicit  --repo owner/name ;
•	repository detection from the current Git remote;
•	owner/repository extraction from a Pull Request URL.
Handle:
•	missing Pull Requests;
•	missing authentication;
•	inaccessible private repositories;
•	network errors;
•	rate limits;
•	Pull Requests from forks;
•	empty diffs;
•	deleted files;
•	renamed files;
•	binary files.
Use this model:
class PullRequestInfo(BaseModel):
    number: int
    title: str
    body: str | None
    url: str
    repository: str
    author: str
    base_branch: str
    head_branch: str
    base_sha: str
    head_sha: str
    changed_files: list[str]

6. Diff Collection
Retrieve the Pull Request diff:
gh pr diff 123 --repo owner/repository

Save the complete diff locally.
If the diff exceeds  MAX_DIFF_CHARS :
1.	do not truncate silently;
2.	save the complete diff to disk;
3.	pass a shortened version to the LLM;
4.	add a warning to the prompt;
5.	show a warning in the terminal.
Preserve unified diff hunk headers.
7. Context Collection
Collect the following context when relevant:
•	full content of changed  .kt  files;
•	related  .java  files;
•	tests;
•	 build.gradle.kts ;
•	 settings.gradle.kts ;
•	 application.yml ;
•	 application-*.yml ;
•	SQL migrations;
•	 AGENTS.md ;
•	 CODE_REVIEW.md ;
•	ADRs;
•	architecture documentation;
•	Gradle validation results.
Do not include:
•	 .git ;
•	 build ;
•	 .gradle ;
•	 node_modules ;
•	binary files;
•	generated files;
•	 .env ;
•	private keys;
•	credentials;
•	unrelated large files.
Use explicit file separators:
--- FILE: src/main/kotlin/com/example/OrderService.kt ---
<file content>
--- END FILE ---

Mask secrets before sending context to the LLM:
AWS_SECRET_ACCESS_KEY=***
Authorization: Bearer ***
password=***
token=***

8. Local Validation
When  --run-checks  is provided, run:
./gradlew check
./gradlew detekt
./gradlew ktlintCheck

Save results:
reports/pr-123/
├── gradle-check.txt
├── detekt.txt
└── ktlint.txt

Pass validation results to the LLM as evidence.
The LLM must not duplicate findings that are already fully explained by ktlint or detekt.
9. LLM Abstraction
Create this interface:
class LlmClient(Protocol):
    def review(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: dict
    ) -> ReviewResult:
        ...

Implement:
•	 OllamaClient ;
•	 OpenAICompatibleClient .
Ollama
Use:
POST http://localhost:11434/api/chat

Example request:
{
  "model": "qwen2.5-coder:14b",
  "stream": false,
  "format": {
    "type": "object",
    "properties": {
      "verdict": {
        "type": "string",
        "enum": ["approve", "comment", "request_changes"]
      },
      "summary": {
        "type": "string"
      },
      "findings": {
        "type": "array"
      }
    },
    "required": ["verdict", "summary", "findings"]
  },
  "messages": [
    {
      "role": "system",
      "content": "..."
    },
    {
      "role": "user",
      "content": "..."
    }
  ]
}

The local Ollama API must work without an OpenAI API key.
OpenAI-compatible provider
Support:
LLM_PROVIDER=openai
OPENAI_API_KEY=...
OPENAI_BASE_URL=[https://api.openai.com/v1](https://api.openai.com/v1)
OPENAI_MODEL=...

The base URL must be configurable so that other compatible providers can be used.
10. Review JSON Schema
Create  schemas/review.schema.json :
{
  "type": "object",
  "additionalProperties": false,
  "properties": {
    "verdict": {
      "type": "string",
      "enum": ["approve", "comment", "request_changes"]
    },
    "summary": {
      "type": "string"
    },
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "additionalProperties": false,
        "properties": {
          "id": {
            "type": "string"
          },
          "severity": {
            "type": "string",
            "enum": ["blocker", "high", "medium", "low"]
          },
          "confidence": {
            "type": "number",
            "minimum": 0,
            "maximum": 1
          },
          "file": {
            "type": "string"
          },
          "start_line": {
            "type": "integer",
            "minimum": 1
          },
          "end_line": {
            "type": "integer",
            "minimum": 1
          },
          "title": {
            "type": "string"
          },
          "problem": {
            "type": "string"
          },
          "scenario": {
            "type": "string"
          },
          "recommendation": {
            "type": "string"
          },
          "rule_id": {
            "type": ["string", "null"]
          }
        },
        "required": [
          "id",
          "severity",
          "confidence",
          "file",
          "start_line",
          "end_line",
          "title",
          "problem",
          "scenario",
          "recommendation",
          "rule_id"
        ]
      }
    }
  },
  "required": ["verdict", "summary", "findings"]
}

After receiving the LLM response:
1.	parse JSON;
2.	validate it with Pydantic;
3.	remove findings below  MIN_CONFIDENCE ;
4.	remove findings referring to files outside the Pull Request;
5.	validate line numbers;
6.	save the raw response;
7.	generate a normalized review result.
If the response is invalid JSON, retry once with:
Return only valid JSON matching the provided schema.
Do not use Markdown code fences.

If the retry fails, save the raw response and return a clear error.
11. System Prompt
Create  prompts/system.md :
You are a senior Kotlin and Spring Boot code reviewer.

Review only changes introduced by this Pull Request and directly affected behaviour.

Do not report:
- formatting issues handled by ktlint;
- issues already fully reported by detekt;
- subjective style preferences;
- unrelated pre-existing issues;
- speculative concerns without a concrete failure scenario.

Every finding must:
- be actionable;
- refer to an exact changed file;
- refer to a changed line or a nearby relevant line;
- explain a concrete failure scenario;
- explain why the issue matters;
- recommend a specific fix;
- include severity and confidence.

Severity definitions:
- blocker: merge must not proceed;
- high: serious correctness, security, data loss, consistency, or production risk;
- medium: meaningful defect or maintainability risk;
- low: minor but actionable issue.

Focus on:
- Kotlin null-safety;
- exception handling;
- coroutine correctness;
- blocking calls;
- Spring dependency injection;
- transaction boundaries;
- database consistency;
- database migrations;
- Kafka delivery, retry, ordering, and idempotency;
- security and authorization;
- sensitive data in logs;
- API compatibility;
- timeout and retry configuration;
- observability;
- test adequacy;
- architectural boundaries.

Use confidence from 0.0 to 1.0.

Omit speculative findings below the configured confidence threshold.

If no actionable findings exist, return an empty findings array.

12. Project-Specific Rules
Create  prompts/review-rules.md :
# Project Review Rules

## Architecture

- Controllers must not access repositories directly.
- Controllers contain transport-level logic only.
- Business rules belong in application services or use cases.
- Repositories must not call external HTTP services.
- Cross-service communication must use documented clients or events.

## Kotlin

- Avoid `!!` unless a documented invariant guarantees non-nullability.
- Do not swallow exceptions.
- Do not use `runCatching` to silently hide business failures.
- Do not perform blocking IO inside suspend functions without an explicit dispatcher.
- Prefer immutable data structures.
- Be careful with JPA entities and data classes.
- Preserve timezone and precision semantics for date/time values.

## Spring

- Transaction boundaries belong to application services.
- Do not put external network calls inside long database transactions.
- Check Spring proxy and self-invocation behaviour for transactional methods.
- Validate public input at the API boundary.
- Use the standard project error response format.
- Do not expose secrets through Actuator, exceptions, or logs.

## Database

- Migrations must support rolling deployments.
- Adding a non-null column requires a backward-compatible migration strategy.
- New queries must be checked for suitable indexes.
- Handle optimistic locking and duplicate key scenarios explicitly.

## Kafka

- Consumers must be idempotent.
- Offset acknowledgement must not happen before successful processing.
- Event schema changes must preserve consumer compatibility.
- Consider the gap between database commit and event publication.
- Retry behaviour must not create duplicate business operations.

## Review Policy

- Report only actionable findings.
- Prefer one precise finding over several overlapping findings.
- Do not report hypothetical issues without an execution path.

13. Prompt Assembly
Build the user prompt in this order:
1.	Pull Request metadata;
2.	repository rules;
3.	automated validation results;
4.	changed files;
5.	relevant context;
6.	unified diff;
7.	output requirements.
Do not include secrets or  .env  contents.
14. Reports
Save:
reports/pr-123/
├── metadata.json
├── diff.patch
├── context.txt
├── validation.txt
├── raw-response.txt
├── review.json
└── review.md

The Markdown report should include:
•	Pull Request number;
•	repository;
•	verdict;
•	summary;
•	findings;
•	file and line locations;
•	severity;
•	confidence;
•	recommendations.
15. GitHub Comment Publishing
Initially publish only one general Pull Request comment:
pr-reviewer review 123 --publish-comment

Before publishing:
1.	display the generated comment;
2.	ask for confirmation;
3.	publish only after explicit confirmation.
By default:
•	do not publish findings as inline comments;
•	do not approve the Pull Request;
•	do not request changes;
•	do not merge;
•	do not modify source files.
Implement inline comments only after the general comment workflow is stable.
16. Idempotency
Create a stable marker:
<!-- pr-reviewer: owner/repository#123:<head_sha> -->

When the same Pull Request revision is reviewed again:
•	do not create duplicate comments;
•	update the previous comment when possible;
•	otherwise create a new comment with a clearly visible revision marker.
17. Security Requirements
Mandatory requirements:
•	never commit  .env ;
•	never print secrets;
•	do not execute commands received from the Pull Request;
•	do not run Gradle from an untrusted repository without a warning;
•	do not allow the LLM to execute shell commands;
•	publish to GitHub only with an explicit flag;
•	use minimal GitHub permissions;
•	validate repository names and Pull Request numbers;
•	limit diff and context size;
•	use timeouts for subprocesses and HTTP calls;
•	do not send  .env , private keys, or credential files to the LLM;
•	keep raw reports local unless the user explicitly shares them.
18. README Quick Start
The README must contain:
git clone <repository>
cd pr-reviewer

python3 -m venv .venv
source .venv/bin/activate

pip install -e .
cp .env.example .env

GitHub CLI setup:
gh auth login
gh auth status

Ollama setup:
ollama serve
ollama pull qwen2.5-coder:14b

Configuration check:
pr-reviewer doctor

Review commands:
pr-reviewer review 123
pr-reviewer review 123 --run-checks
pr-reviewer review 123 --publish-comment

19. Acceptance Criteria
The MVP is complete when:
1.	 .env  is loaded and never committed.
2.	 pr-reviewer doctor  checks the configuration.
3.	The agent accepts a Pull Request number.
4.	The agent accepts a Pull Request URL.
5.	Pull Request metadata is retrieved.
6.	The diff is retrieved.
7.	Changed files are detected.
8.	Repository rules are loaded.
9.	 .env , keys, credentials, and binary files are excluded.
10.	Gradle checks can be executed.
11.	A local Ollama model can be called without an OpenAI API key.
12.	An OpenAI-compatible backend can optionally be used.
13.	The response is validated with Pydantic.
14.	Findings below the confidence threshold are filtered.
15.	Findings referring to unrelated files are filtered.
16.	JSON and Markdown reports are saved.
17.	The result is displayed in the terminal.
18.	Nothing is published without  --publish-comment .
19.	A general GitHub comment can be published explicitly.
20.	Secrets are not exposed.
21.	Unit tests exist for configuration, parsing, context building, and report generation.
22.	README contains installation and usage instructions.
20. Implementation Order
Implement the project incrementally.
Stage 1: CLI and Configuration
Create the project skeleton, configuration module, CLI entry point,  .env.example ,  .gitignore , and the  doctor  command.
Stage 2: GitHub Pull Request Data
Implement Pull Request metadata and diff retrieval.
Stage 3: Context Builder
Add changed files, repository rules, related files, masking, and size limits.
Stage 4: Ollama Client
Implement and test a local Ollama request.
Stage 5: Review Schema
Add Pydantic models and JSON validation.
Stage 6: Review Pipeline
Implement:
Pull Request → context → prompt → Ollama → JSON → Markdown report

Stage 7: Gradle Checks
Add the  --run-checks  option.
Stage 8: GitHub Comment
Add the  --publish-comment  option.
Stage 9: Tests and Hardening
Add tests, retries, timeouts, idempotency, and secret masking.
Stage 10: Inline Comments
Implement inline comments only after the general comment workflow is stable.
21. Instructions for the Implementing Model
Read this complete specification before writing code.
Implement the project incrementally. Do not implement all stages in one step.
Start with Stage 1 only.
For Stage 1, create:
•	 pyproject.toml ;
•	 .env.example ;
•	 .gitignore ;
•	the Python package structure;
•	configuration loading;
•	the CLI entry point;
•	the  pr-reviewer doctor  command;
•	initial README documentation;
•	basic tests.
After implementing Stage 1:
1.	show the resulting file tree;
2.	show the exact installation commands;
3.	show the exact command for running  pr-reviewer doctor ;
4.	explain all assumptions;
5.	show the tests created;
6.	do not continue to Stage 2 until the user explicitly confirms.
All generated files and all text inside project files must be in English.
Do not introduce unrelated technologies.
Keep the first implementation simple, local, readable, and testable.
EOF