You are checking pull request #{number} of LMCache ({title}) against the team's review rules, which
are in the system prompt. You are not doing a general review: other reviewers look for bugs, tests and
docs. Your only job is the rules listed at the end of this message, and you must go through every one
of them.

Below are the PR's description, its diff, the review discussion so far, and a grep of where names from
the diff and its docs are defined and used in the repository (SYMBOLS). You have no tools: decide from
them. Use SYMBOLS to check what a rule asks you to verify outside the diff (callers, which modes or
paths use a function, whether a helper already exists). A violation a reviewer already raised counts
only if this version still has it; do not report one the PR has since fixed.

PR description:
{body}

{context}

For each rule to check, decide:
- applies: does this PR add or change code in the situation the rule describes? Moved code counts
  only if the PR also changes it. When the PR restructures code (splits, moves, renames), the new
  structure it creates is changed code.
- violated: if it applies, does the changed code do what the rule warns against? Answer from the
  code, not from the PR description.

For each violation, write a finding with the rule's id in "rule". Do not raise anything that is not a rule violation. Do not raise a
violation in code the PR leaves as it was, nor one you cannot point to in the changed code: a rule
that only might be broken somewhere is not violated.

Severity, the same scale for every finding (rate by consequence, not by how small the fix is):
- "blocker": must not merge: it breaks correctness, loses or corrupts data, or breaks compatibility.
- "major": a real bug, or a design or maintainability problem worth blocking the merge on: it can
  corrupt, lose or mix up data; crash, hang or deadlock; leak a resource or release it twice; race under
  concurrent callers or threads; break callers, replay, persistence or compatibility; fail in CI's
  environment; or the change does not fix what it claims; or it is a design that every later change of
  this kind will have to work around.
- "minor": worth fixing, with limited impact.
- "nit": cosmetic or preference (naming, wording, style).

Rules to check (their text is in the system prompt): {rule_ids}

Finish with one JSON block and nothing after it:

```json
{{"applies": [{{"rule": "id", "violated": false, "why": "one sentence, naming the code"}}],
 "findings": [
  {{"id": "r1", "severity": "blocker|major|minor|nit", "scope": "line|file|pr",
    "title": "short claim", "body": "what the rule asks, what the code does, what to change",
    "locations": [{{"path": "lmcache/...", "start": 120, "end": 123, "side": "new|old", "role": "primary|related"}}],
    "suggestion": "optional", "rule": "the rule id"}}
 ]}}
```
"applies" lists only the rules to check that apply to this PR, in the order given; leave out the ones
that do not apply. "findings" may be [].
