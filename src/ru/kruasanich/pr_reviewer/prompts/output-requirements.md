# Output requirements

- Return only a JSON object that matches this JSON Schema. Do not use Markdown code fences and do
  not add text before or after the JSON.

$schema

- Write summary, title, problem, scenario and recommendation in $language. Keep code, identifiers,
  file paths and log messages as they are.
- file must be a path from the changed files list, exactly as written there.
- start_line and end_line are line numbers of the new file from the unified diff; point at the
  changed line or the nearest relevant line.
- confidence is from 0.0 to 1.0: your own honest estimate that the finding is real.
- id is F1, F2 and so on.
- rule_id is a skill name, a baseline rule id such as KT-2, or null.
- verdict: request_changes when there is a blocker or high finding, comment for other findings,
  approve when there are none.
