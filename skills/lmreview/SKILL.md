---
name: lmreview
description: AI review of GitHub pull requests with lmreview, which reviews with rules learned from each repository's own reviewers, and the operations around it — follow a repository (review its open PRs, post the reviews), retract or repost a review, and teach the reviewer (sync, round, book judge/distill/vet/compress/retain/prune, status). Use when the user asks lmreview to review a PR (a github.com/<owner>/<repo>/pull/<n> link or a number, e.g. "lmreview 5876", "帮我 review 一下 5876"), to watch a repository or review all its PRs, to retract or repost an AI review, or to learn, distill, vet or check the rulebook.
---

# lmreview

The plugin bundles the `lmreview` Python package (standard library only, no pip install).
The plugin root is two levels above this skill's base directory (`<base>/../..`); `${CLAUDE_PLUGIN_ROOT}`
names the same folder when it is set. Every command below is run as

```bash
ROOT="${CLAUDE_PLUGIN_ROOT:-<base>/../..}"
LMR() { PYTHONPATH="$ROOT" python3 -m lmreview "$@"; }
```

(`bin/lmreview` in a checkout does the same.) `LMR <command> --help` is the reference for every flag;
`$ROOT/docs/usage.md` explains the process and the state.

## 0. Rules for the agent

- **GitHub writes.** Only these write to GitHub: `watch start` / `watch run` / `watch review` on a repository
  whose `post` setting is on, `watch retract` and `watch repost`. Run them only after the user asked for that
  write in this conversation; approval for one batch does not cover the next. Everything else only reads.
- **Money.** Commands marked *paid* run headless Claude Code on the user's account. Before a paid batch, say
  what it covers (which PRs or samples, how many) and the estimate, then run it. A review is about $0.70
  median (p90 $1.50); a learning `round` is about $5 per sample. `--max-cost 0` or `--dry-run` prints the
  plan for free: use it first when the size is unclear.
- **State.** Change a rulebook or ledger only through these commands; never edit `state/` files by hand.
  Every step is logged in `state/log.jsonl`.
- **Long runs.** Reviews take 5–15 minutes, learning rounds longer: run them in the background, tell the
  user, and do not poll in a loop.

## 1. Preflight (once per session)

Stop with a clear message if any fails:

- `python3 --version` is 3.10 or newer; `git --version`.
- `claude --version` (reviews run a headless Claude Code and bill the user's own account).
- `gh auth status` (the user's GitHub login: read for reviews, write only for the commands above).

On first use lmreview clones the repository (blobless; LMCache: about 20 s and 330 MB). Tell the user once.

## 2. Where a repository's state lives

Each repository has its own rules (the "book"), ledger and data:

- **LMCache/LMCache**: the plugin's own `lmreview/state/`. A bare PR number means this repository.
- **Any other repository**: a *home* at `~/.cache/lmreview/watch/<OWNER>__<NAME>/`, created once with
  `LMR watch add OWNER/NAME` (free: clone, prompts, an empty or copied book, `config.toml`). `review` with a
  link to such a repository runs in its home by itself. If a command stops with "has no lmreview state yet",
  offer to run `watch add`.

To run `status`, `sync`, `round` or `book ...` on a home, point lmreview at it first:

```bash
H=~/.cache/lmreview/watch/OWNER__NAME
export LMREVIEW_GH_REPO=OWNER/NAME LMREVIEW_REPO=$H/repo LMREVIEW_DATA=$H/data \
       LMREVIEW_STATE=$H/state LMREVIEW_CONFIG=$H/config.toml
```

Do not run them while the watcher is in a cycle on that home: check `LMR watch status`, and if needed
`LMR watch stop` first and `LMR watch start` after.

## 3. Review one PR (paid, local only)

```bash
LMR review <PR number or link> [--commit <sha>] --format json > <scratch>/lmreview-<n>.json
```

- Use `--format md` if the user just wants the report, `--deep N` for N independent main reviews (costs
  about N times more), and `--prior REVIEW.json` for a follow-up of an earlier head. Do not pass
  `--reviewer` unless asked.
- A PR stacked on another open PR of its author is reviewed only on its own layer by default; the
  review's first lines name the base. `--base branch` reviews the whole diff, `--base N|SHA` from there.
- A branch with no PR yet: `LMR review --local [PATH] [--commit REF] [--base REF]` (PATH: a checkout of
  this repository, default the current directory; base: default where it forked from the base branch).
  The commit messages stand in for the description.
- Report from the JSON: **blocker** and **major** findings in full (location, problem, suggested fix);
  **minor** and **nit** as one line each at the end; never drop any. If asked, check a finding against the
  code at the reviewed commit before the user acts on it.
- `review` never posts. If the user wants comments on the PR, use the watch commands (§4), or draft the
  comments, show the exact text and lines, and post only after the user says so.

## 4. Follow a repository (watch)

| Goal | Command | Cost / writes |
| --- | --- | --- |
| set it up | `LMR watch add OWNER/NAME [--post] [--learn] [--from WHEN]` | free |
| see what a cycle would do | `LMR watch run OWNER/NAME --once --dry-run` | free |
| change settings | `LMR watch set OWNER/NAME [--post/--no-post] [--learn/--no-learn] [--from WHEN] [--max-reviews N] ...` | free |
| review chosen PRs now | `LMR watch review OWNER/NAME [--prs N ...] [--oldest N] [--newest N] [--from/--to WHEN] [--again] [--dry-run]` | paid; posts if `post` is on |
| follow in the background | `LMR watch start [--interval S]`, `LMR watch stop` | paid each cycle; posts if `post` is on |
| progress, settings, spend, backlog | `LMR watch status` (log: `~/.cache/lmreview/watch/watch.log`) | free |
| take an AI review back | `LMR watch retract OWNER/NAME PR [--review ID]` | writes GitHub |
| post a saved review again | `LMR watch repost OWNER/NAME PR` | writes GitHub |

- "Review all the PRs of X": run `watch review X --dry-run` first and report the count and the estimate
  (count × $0.70–1.10). Then run `watch review X` (all at once), or `watch start` to spread the work over
  cycles of `--max-reviews` PRs (default 10) every 10 minutes. Both skip heads already reviewed, drafts and bots.
- On GitHub, a maintainer (admin or maintain role) asks for a review now by commenting `/lmreview review` (or `/lmreview deep`)
  or adding the label `lmreview-review`; the next cycle (within about 10 minutes) takes it first. Each head shows
  a commit status `lmreview` (in progress / N blocker/major open / ready / needs a human).
- A cycle reviews a head only after the PR has had no new commit for `--quiet-minutes` (default 30), so an author
  still pushing is not reviewed on every push; asked reviews do not wait.
- If the backlog in `watch status` grows, raise `--max-reviews` (more reviews at once, faster quota use).
- A new push to a reviewed PR gets a follow-up review that tracks the earlier findings. After two clean
  rounds, an author dispute, or `--max-rounds` rounds, the PR is labeled `lmreview-ready` or
  `lmreview-needs-human`. A PR labeled `lmreview-deep` gets a deep review.
- With `--learn`, the watcher also learns from human reviews once they settle (`--settle-hours`, default 24):
  it runs `round` (§5) on those samples, within `--round-cost`.

## 5. Teach the reviewer (learning)

The ground truth is the repository's human review comments. A sample is one PR commit a human reviewed.

```
sync ─> round: review ─> judge ─┬─> covered (the reviewer already finds it)
                                └─> to_distill ─distill─> candidate ─vet─┬─> resolved: promoted as the next version
                                                                          └─> retried, then needs_human
```

| Step | Command | Cost |
| --- | --- | --- |
| collect PRs and samples | `LMR sync [--since T]` | free |
| where the book stands | `LMR status` | free |
| the whole loop on samples | `LMR round PR[:commit] ... [--review-cost $] [--judge-cost $] [--distill-cost $] [--vet-cost $]` | paid |
| judge runs, file comments in the ledger | `LMR book judge [--prs N ...] [--max-cost $]` | paid, cached |
| write a candidate from to_distill | `LMR book distill [--prs N ...] [--limit N] [--max-cost $]` | paid |
| check the candidate, promote what works | `LMR book vet [--reps N] [--all] [--max-cost $]` | paid (cached runs free) |
| make the book smaller | `LMR book compress [--stage trim\|merge]`, then `book vet` | paid |
| re-check that learned points stay caught | `LMR book retain [--prs N ...] [--max-cost $]` | paid, cached |
| list, then retire, rules mostly judged invalid | `LMR book prune`, `book prune --apply` | free |
| start a book, go back, drop the candidate | `LMR book init FILE.jsonl`, `book rollback vNNNN`, `book discard` | free |

- The usual path is `sync`, then `round` on the new samples. The single `book` steps are for finishing or
  repairing a round, e.g. `book vet` after a `distill` that stopped at its cost cap.
- Before a paid `book` step, print its plan with `--max-cost 0` and report it. Report afterwards from the command's
  own summary and `LMR status`: versions promoted, points resolved / failed / needs_human, and the cost.
- A promoted version is used by the next review. For LMCache/LMCache it ships when `lmreview/state/` is
  committed; ask before committing or pushing.
- Do not change the reviewer prompts (`prompts/*.md`) to fix a review: that changes the prompt id and
  invalidates cached runs and measured recall. Fix it by learning a rule instead.
