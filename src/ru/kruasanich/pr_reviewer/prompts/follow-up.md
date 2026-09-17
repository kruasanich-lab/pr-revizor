# Follow-up round

An earlier review of this pull request left the findings listed below. The author has pushed new
commits since. Decide what happened to each finding and whether the new commits introduced defects
of their own.

For every earlier finding return a state:

- `fixed`: the new code closes it. Name the line that closes it in the evidence. A commit message,
  a reply or an intention is not evidence; only code is.
- `partial`: the change addresses part of the finding and leaves a path open. Say which path.
- `open`: nothing in the new commits changes it. This is also the answer when the finding was
  about code the new commits did not touch.

Judge from the code at the new head revision, shown as full files below, and from the diff of the
new commits. When the two disagree, the files win: they are the current state.

Report a new finding only for a defect the new commits introduced, including a fix that opens a
new hole: a compensation with a window, a state without a terminal, a guard the fix can bypass.
Do not repeat an earlier finding as a new one, and do not report defects that were already there
before these commits.
