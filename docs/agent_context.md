# What each agent sees

One eval sample = (PR, commit C that a human reviewed). t0 = time of the first human review on C.
Gold = all human (non-author, non-bot) reviews on C, merged across reviewers.

## Launch (both agents)

| | |
| --- | --- |
| Model | Opus 5.5 via headless `claude -p` |
| Flags | `--restricted --tools Read,Grep,Glob --strict-mcp-config --permission-mode dontAsk --effort <e>` |
| Tools | Read, Grep, Glob, confined to the working directory |
| Not available | shell, network (WebFetch/WebSearch), subagents, MCP, git history |
| Auto-loaded context | Claude Code system prompt + tool definitions only. Verified: no CLAUDE.md, memory or skills are auto-loaded under `--restricted` |
| Effort | explicit, recorded in every output; reviewer `high`, judge `high` |

`--allowedTools` alone is not a sandbox: the user's `defaultMode: auto` approved file reads outside
cwd, curl, web fetch and subagents (probe, 2026-11-09). Runs made before the hardening are in
`data/runs/_contaminated/` and must not be used.

## Workspace (identical for both agents)

| Path | Content |
| --- | --- |
| repo files | full snapshot of C via `git archive` (incl. the repo's own CLAUDE.md, AGENTS.md, .claude/skills, as on the base branch when the PR changes them: the reviewer is told to read them, so the PR must not write them); no `.git` |
| `PR.diff` | `git diff merge-base(dev@t0, C)..C`; C = the PR head the reviewer saw at t0 (GitHub's review commit can be a later push; `asof.commit_at` corrects it) |
| `PR_HISTORY.md` | discussion strictly before t0: inline threads + replies, review bodies, PR comments, bot comments; each text as it read at t0, not as later edited |
| `_context/vllm/` | only for prompts that declare `<!-- context: vllm -->` (e.g. v0c): the `vllm/` package of vLLM main at the last commit before t0 (the LMCache prompts declare it: LMCache CI runs vLLM nightly); live review: current main |
| `_context/dev_since_base.md` | only for prompts that declare `dev` (the production prompt), and only when such commits exist: commits on the base branch between the PR's merge-base and the base tip at t0 that touch the PR's files, plus their diff on those files (capped at 150k chars); live review: current base tip |

## Prompt

| | Reviewer | Judge |
| --- | --- | --- |
| PR number, title, description (replay: as they read at t0, from GitHub's edit history; see `lmreview/history.py`) | yes | yes |
| Task | review C; read CLAUDE.md/AGENTS.md if present | classify human comments, match them to AI findings, judge each AI finding's validity against the code |
| Human reviews on C (gold) | **no** | yes |
| AI findings | — | yes |

## Nobody sees the future

Nothing after t0 is shown to either agent: later commits, replies to the gold comments, whether a
comment was addressed. Such post-hoc evidence (e.g. "the lines an AI finding points at were changed
later in the PR") is computed by scripts and reported next to the judge's verdict, not fed to it.

## Finding format (schema_version 2, `lmreview/schema.py`)

```json
{"id": "f1", "severity": "blocker|major|minor|nit", "scope": "line|file|pr",
 "title": "short claim", "body": "what is wrong, why, what to change",
 "locations": [{"path": "...", "start": 120, "end": 123, "side": "new|old", "role": "primary|related"}],
 "suggestion": "optional fix", "rule": "optional team-rule id"}
```

- `scope`: `line` = specific code (also when it spans several places: list them all);
  `file` = a file as a whole; `pr` = no specific code at fault (description vs code, splitting,
  direction). `locations` may be empty only for `pr`.
- Locations may be outside the diff ("this should also change"). `side: old` = deleted code.
- Run files store findings in this shape and are validated on write; legacy `{path, line}`
  findings are upgraded on read. The judge refers to findings by `id`; a human comment may match
  several findings (`matched_ai` is a list, with `match_why`).
- Rendering (Markdown / GitHub) is separate: e.g. a primary location inside the diff can become an
  inline comment (blocker/major, or citing a team rule; off the diff's lines: a comment on a file of the
  diff); the other minor/nit are one folded comment of their own; the review body is the summary.
