# Output requirements

- Return only a JSON object that matches this JSON Schema. Do not use Markdown code fences and do
  not add text before or after the JSON.

$schema

- Write summary, evidence and the text of new findings in $language. Keep code, identifiers, file
  paths and log messages as they are.
- revisions must contain exactly one entry per earlier finding, with the same id.
- evidence is one or two sentences: the line that closes the finding, or what is still missing.
- new_findings follow the rules of a review: file is a path from the changed files list,
  start_line and end_line are line numbers of the new file, confidence is from 0.0 to 1.0, and
  findings below $min_confidence are not reported. Their ids are N1, N2 and so on.
- summary says what the new commits closed and what is still open.
