# The other side of the same task

The pull requests below belong to the same change, in other repositories. Their diffs follow.
They are the reason this review exists in the form it does: each side is sensible on its own, and
the defect lives between them.

Check the pair, not the two halves:

- the wire contract on both sides. A field that changes meaning, a value removed from an enum, a
  status renamed, a required field that becomes optional. A deployed client that branches on the
  old value fails silently, on HTTP 200.
- who owns a rule that both sides implement. A mapping applied on the way out and applied again on
  the way in is dead code today and a defect the day one side stops.
- the order of deployment, in both directions. It is only safe when the second side tolerates the
  old answers of the first, and when rolling the first back does not break the second.
- migration numbers and shared model artefacts: a collision shows up as a merge conflict, not as a
  compile error.

Report the finding against the side you are reviewing. When the defect is only visible as a
mismatch, say which side you would change and why.
