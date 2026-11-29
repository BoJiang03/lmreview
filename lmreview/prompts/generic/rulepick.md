You are about to check pull request #{number} of @PROJECT@ ({title}) against the team's review rules,
which are in the system prompt. The rulebook is long, so first pick the rules worth checking. Below are
the PR's diff, discussion and SYMBOLS.

{context}

Rules you may pick from (their text is in the system prompt): {rule_ids}

Pick every rule whose situation ("when") this PR's added or changed code could be in. When unsure, pick
it: a rule left out is never checked, a rule picked costs one more look.

Finish with one JSON block and nothing after it:

```json
{{"picked": ["rule id", "..."]}}
```
