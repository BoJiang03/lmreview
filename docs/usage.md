# Using lmreview

lmreview works on any GitHub repository; LMCache/LMCache and LMCache/LMCache_inprocess are the two that use
it today, and the examples below use them. Two kinds of users:
- **Reviewers** run an AI review of one PR on their own machine.
- **Operators** set a repository up, follow it (`lmreview watch`), and run the process that teaches the
  reviewer that repository's rules.

`lmreview review` posts nothing: its output stays local. Only `lmreview watch` with `--post` writes to
GitHub (a review on the PR, and with `--book-repo` the published rulebook).

## Reviewers: review a PR

### Setup (once)

1. Install the `claude` CLI and log in. Reviews are billed to your own Claude account.
2. Install the `gh` CLI and run `gh auth login`. `lmreview review` only reads from GitHub.
3. Install `git` and Python 3.10 or newer.
4. Install lmreview as a Claude Code plugin. In Claude Code, type:

```
/plugin install lmreview --marketplace BoJiang03/lmreview
```

Answer `y` to add the marketplace, then pick a scope (user is the default). Or just tell Claude Code
"安装这个 plugin: https://github.com/BoJiang03/lmreview" and it runs the same two steps
(`claude plugin marketplace add BoJiang03/lmreview` and `claude plugin install lmreview@lmreview`).
The plugin bundles the Python package (standard library only), so there is no pip step.
Update later with `claude plugin update lmreview@lmreview`.

Without the plugin, the CLI also works on its own: `pip install git+<this repo>`, or `bin/lmreview` from a checkout.

Each repository is reviewed with its own rules. This checkout's own repository is LMCache/LMCache (its rulebook is
`lmreview/state/`); any other is set up once with `lmreview watch add OWNER/NAME` (free), which creates its home
with its prompts and rulebook. On first use lmreview clones the repository (blobless; LMCache: about 20 s and
330 MB), and vLLM too when a prompt asks for it (the LMCache prompts do).

### Run

In Claude Code: "lmreview https://github.com/LMCache/LMCache/pull/5876" (or a PR number of this checkout's repository).
The skill checks prerequisites, runs the review in the
background, shows blocker/major in full and folds minor/nit, and can verify a finding against the code.
It drafts PR comments only on request and posts nothing without your explicit OK.

From a shell:

```bash
lmreview review https://github.com/OWNER/NAME/pull/123   # review the PR's current head
lmreview review 123 --repo OWNER/NAME                     # the same
lmreview review 5876 --commit 1a2b3c4                     # this checkout's repository, a specific commit
lmreview review 5876 --format json > r.json
lmreview review 5876 --deep 5                             # deep review: up to 5 main reviews, merged
lmreview review 7311 --base 6084                          # only the changes since PR 6084's head
lmreview review --local ~/src/LMCache-feat                # a local branch with no PR, its HEAD
lmreview review --local . --commit HEAD~1 --base HEAD~3   # two local commits
```

- **A branch with no PR** (`--local [PATH]`, default the current directory, a checkout of this state's
  repository): reviews `--commit` (default HEAD) against `--base` (a ref or sha of that checkout; default
  where it forked from the base branch on GitHub now). Its commits are pushed into lmreview's clone under
  `refs/lmreview-local/`; nothing goes to GitHub. The commit messages stand in for the PR description, and
  there is no discussion and no prompt-injection screen. `--out` writes no GitHub payload.

- **Stacked PRs.** GitHub cannot base a fork's PR on another fork branch, so a PR stacked on another one has the
  main branch as its base, and its diff holds every layer below it. By default (`--base auto`) a PR whose
  author has another open PR whose head is below it (and not on the base branch) is reviewed only on its own
  layer: the changes since the nearest such PR's head. The review says so in its first lines; when several
  such PRs are not in one line, it reviews the whole diff and says why. `--base branch` reviews the whole diff
  against the base branch; `--base N` or `--base SHA` reviews the changes since PR N's head or that commit,
  which must be below the reviewed commit. `lmreview watch` uses the default. A parent PR that was already
  squash-merged is no longer below the child: rebase the child onto the base branch first.

- A review takes 5–15 minutes and costs about $0.70 of Claude usage (median; p90 $1.50), more for large PRs.
- **Output** is Markdown on stdout:
  - blocker and major findings are shown in full;
  - minor and nit findings are folded, never dropped;
  - each finding gives its location(s), any related places (which may be outside the diff), and a suggested fix.
- **What the AI sees:**
  - a snapshot of the PR's code;
  - the PR diff against its base;
  - the PR's discussion so far;
  - extra context a prompt declares (the LMCache prompts: the vLLM source the PR runs against).
- **What it cannot do:** run shell commands, access the network, or read anything outside that snapshot (see `docs/agent_context.md`).
- **Deep review** (`--deep N`, for large or risky PRs): independent main reviews, merged. Two run at once with
  the rule check, then one more at a time while the last one found a blocker/major problem no earlier one did,
  up to N. One small call groups the findings that raise the same problem (across files too) without rewriting
  them; each shows how many reviews raised it ("found by 3/4 reviews"). On test3, 1 / 3 / 5 reviews found about
  60 / 70 / 74% of the human blocker/major points; each review costs about $0.4.
- `--reviewer` selects a reviewer version. The default is the version that has been validated; you normally don't set it.

### Treat it as a first round

It reports everything it finds, so expect more findings than a human would write. Use blocker and major findings as things to check. Minor and nit findings are suggestions.

## Operators

Design: `docs/mechanism.md`.

### Set a repository up and follow it

```bash
lmreview watch add OWNER/NAME                 # its home: clone, prompts, rulebook v0001, settings (free)
lmreview watch run OWNER/NAME --once --dry-run   # what a cycle would review and learn (free)
lmreview watch set OWNER/NAME --post --from now --book-repo YOU/PUBLIC_REPO
lmreview watch start                          # every 10 minutes, in the background; `watch status`, `watch stop`
```

- **Prompts.** A repository of the LMCache organization gets the LMCache prompts (`lmreview/prompts/`); any
  other gets the generic ones (`lmreview/prompts/generic/`), rendered into `<home>/prompts/` with its name
  and GitHub description. Edit them there for the project's conventions (`--prompts DIR` brings your own).
- **Rulebook.** Starts empty, or from another repository's book (`--book`; the LMCache prompts start from
  LMCache's). It is the repository's own from then on and numbered from v0001. The comments behind copied
  rules are kept in `<home>/state/sources.json`, so a review can still link a rule to where it was learned.
- **Settings.** `<home>/config.toml` on top of `lmreview/config.toml`: `[project]` (name, description, source
  file types), `[dataset]` (main branch, the date from which PRs are collected and learned from).
- **Which PRs, one rule for both ways.** A PR is reviewed when it is in range and its head has not been
  reviewed (no drafts, no bots); a new push is a new head, so it is reviewed again. The range is by creation
  time: `--from WHEN --to WHEN` (a date YYYY-MM-DD, an ISO time, or `now`; a `--to` date includes that day).
  - **Following** (the watcher): `watch set OWNER/NAME --from 2026-11-25` (no `--to`: new PRs keep coming in),
    then `watch start`. Each cycle (every 10 minutes) takes the oldest created first, up to `--max-reviews`
    (default 10), all at once. `--from now` reviews only PRs opened from now on.
  - **Once** (now, then done): `watch review OWNER/NAME` with the same `--from/--to`, and `--oldest N` /
    `--newest N` (by creation time) or `--prs N ...`; `--again` also takes heads already reviewed, `--dry-run`
    lists them. It ignores the watcher's range, posts by the `post` setting, learns nothing, and waits for a
    cycle in progress. Both share one record, so the watcher does not review again what was reviewed once.
- **Follow-ups and stopping.** A new head of a reviewed PR gets a follow-up review: the earlier AI findings
  are tracked (fixed / open / disputed / withdrawn, replied to in their threads), repeats are not raised again. A PR is handed to people when two reviews in a row find no
  blocker/major, when the author disputes one, or after `--max-rounds` (5) rounds: it is labeled
  `lmreview-ready` or `lmreview-needs-human` and not reviewed again on its own. `lmreview review N --prior
  REVIEW.json` runs a follow-up by hand. See docs/followup-review.md.
- **Waiting for a quiet PR.** A cycle reviews a head only once the PR has had no new commit for `--quiet-minutes`
  (default 30): an author still pushing gets one review of where they stop, not one per push. An asked review
  (below) does not wait.
- **Asking for a review.** A maintainer (admin or maintain role; not a PR author with only write access) comments `/lmreview review` (or `/lmreview deep`) on a PR, or
  labels it `lmreview-review`: the next cycle reviews its head first, even a head already reviewed or a PR already
  handed to people. The watcher answers the comment with an 👀 reaction and removes the label. A command counts once.
  When an asked review of a PR handed over as ready finds a blocker/major, the PR is taken back: the
  `lmreview-ready` label comes off and its pushes are reviewed again. A `needs-human` PR stays with people.
- **Status on the commit.** Each reviewed head gets a commit status `lmreview` next to the PR's checks: pending while
  it is reviewed or waits for its confirmation review, then "N blocker/major open", "no blocker/major" or
  "ready for human review" / "needs a human", linked to the review (error after 3 failed tries).
- **Backlog.** `watch status` shows, per repository, the heads waiting (asked by people, to confirm), the longest
  wait, and how many cycles clear them. More at once: `watch set OWNER/NAME --max-reviews N`.
- **Deep review.** A PR labeled `lmreview-deep` gets a deep review (`--deep-label`, `--deep N`, default 5;
  `--deep-label ''` turns it off). A head already reviewed normally is reviewed again once the label is added.
- **Posting.** A GitHub review per PR head: a summary, and a thread per blocker/major finding or finding
  citing a team rule (a comment on its line of the diff, else on a file of the diff), plus one thread for the
  folded list of the other minor/nit, each saying whether it
  rests on a team rule or is general review. A review is posted once: if the watcher stopped after posting, it records it without posting again. `watch retract OWNER/NAME PR` takes one back (GitHub cannot delete
  a submitted review); `watch repost` posts a saved one again in the current format.

### The process and its state

Per repository: one prompt, one book in use, versions of it, and a ledger of the human comments. Everything
that changes is in its state directory: `lmreview/state/` (in git) for this checkout's repository,
`<home>/state/` for a watched one (see `lmreview/state.py`):

| What | Where | Changed by |
| --- | --- | --- |
| reviewer prompts (main review, rule check, rule pick: one prompt id) | `lmreview/prompts/reviewer.md`, `rulecheck.md`, `rulepick.md` | people (git) |
| settings: review, judge, distill, vet, retain, compress, cost caps, paths | `lmreview/config.toml` (override: `LMREVIEW_CONFIG`) | people (git) |
| book in use / every version | `state/HEAD.json`, `state/book.jsonl` / `state/history/vNNNN.jsonl` (+ `.meta.json`) | `vet`, `prune`, `rollback`, `init` |
| candidate waiting for vet | `state/candidate/` | `distill`, `compress` |
| one row per human comment point (`<id>`, or `<id>:<k>` when a comment makes several) | `state/ledger.jsonl` | `judge`, `distill`, `vet`, `retain` |
| comment annotations: points, type, severity (cache, once per sample) | `data/annotations/a1/` | `judge` |
| every prompt used, by id | `state/prompts/p<sha8>.*` | automatic |
| what happened | `state/log.jsonl` | every step |
| runs, scores (cache) | `data/runs/<reviewer>/`, `data/scores/...` | `review`, `judge` |

A sample is one PR commit a human reviewed (`#3776@33b257aa`); its human comments are the ground
truth. The ledger files each change-request / nit comment of a judged sample:

```
review ─> judge ─┬─> covered        (the reviewer found it)
                 └─> to_distill ─distill─> candidate ─vet─┬─> resolved     (an entry makes the reviewer find it)
                       ▲     │                            └─> failed attempt ─┐
                       │     └─> not_rulable (context / not an issue / declined)
                       └──────── tries < max_tries ───────────────────────────┤
                                          tries = max_tries ─> needs_human
```

Severity tiers (`[tiers]`, from the point's annotation): major+ / minor / nit get 3 / 2 / 1 distill attempts.
retain counts a major+ or minor point learned when every run catches it, a nit when one does; a missed point
goes back to distill 2 / 1 / 0 times, then a major+ one goes to a person and a minor / nit one stays
learned, marked `unretained`. vet does not fail a change for losing a nit point (`vet_tolerate`); the
row is marked `unretained` instead. After a compress passes vet, retain re-checks every retained point behind an entry it
merged, retired or rewrote (vet only samples a few of them, once). `lmreview status` and retain report by tier.

The data (`data/`, not in git; a watched repository's is in its home): `lmreview sync` collects recently
updated PRs from GitHub into `data/raw/pr/`, recovers force-pushed commits into the clone, and writes
`data/dataset/{prs,comments,samples}.jsonl` (lmreview/dataset.py). Each PR's split (train / test / new)
comes from its creation date (`[dataset] train_before`, `test_before`, `after`); learning uses train only.
`[dataset] train_prs = [N, ...]` makes the listed PRs train whatever their date, to learn from chosen test
PRs on purpose (they leave the held-out set). It takes effect at the next `lmreview sync`, which rebuilds
the samples.

A point a human raised outside GitHub (a Q&A review, a review of one's own PR, which GitHub gold leaves out as
the author's) is added as a manual comment, one JSON row in `<state>/manual_comments.jsonl`: `id` (from
10^12 up), `pr`, `commit` (full sha of the code it is about), `path`, `line` (and `line_lo`), `author`,
`created`, `body` written as the reviewer would say it, and optionally `diff_hunk` and `note` (where it came
from). The next `lmreview sync` makes it gold of that commit, and `round` learns from it like any comment: a
rule is never written into the book by hand, so it still has to pass vet and retain, and it links back to the
comment. The PR must be train (`train_prs` if its date is not).

### Reviewer names

`<prompt>[+<book>][@<effort>][-rc|-ro]`, e.g. `pdba46ca9+v0032@medium-rc`. The prompt id hashes the
three prompt files and the review settings (`[review] rulecheck_effort`, `rulecheck_stage_words`);
the default is the current prompt with the book in use (`lmreview status`).

- `-rc`: the main review plus a rule check, one more agent that lists the rules that apply, each with
  violated and why (rules it leaves out do not apply). The rule check has no tools: the whole book (active
  entries) is its system prompt, the same for every PR, so calls after the first read it from the prompt
  cache; the diff, discussion and the ids of the rules to check follow in its message.
  Past `rulecheck_stage_words`, one call first picks the rules worth checking from their "when" lines.
  The findings of both are listed side by side. This is the production reviewer.
  With a `rules: checkonly` prompt the main review gets no rules; the rule check alone owns them.
- `-ro`: the rule check alone. vet and retain replay with it.

The reviewer sees each rule's id, kind, when, expect and why, never its `examples`.

### Commands

Paid commands take `--max-cost` (`round` takes one per step; the defaults in `[budget]` are $1000, i.e. no
cap in effect). They stop starting new LLM calls once they reach it, and `0` prints the plan only.

| Command | What it does |
| --- | --- |
| `lmreview sync [--since T]` | Pull recently updated PRs and rebuild the samples (one per PR and human-reviewed commit). Free. |
| `lmreview round PR[:commit] ...` | review, judge, confirm new misses with a second run, then distill + vet (with every comment still to_distill from earlier rounds, on any PR) until the comments settle; retain after judge and vet; compress + vet when the book is over `[compress]` words. A bare PR number means its commits with a missed comment. |
| `lmreview status` | Book in use, candidate, ledger counts. |
| `lmreview book judge [--prs N ...]` | Judge the current reviewer's runs and file the comments in the ledger. |
| `lmreview book distill [--prs N ...] [--limit N] [--compress]` | `to_distill` comments to a candidate book: attribute, write, consolidate. |
| `lmreview book vet [--reps N] [--all]` | Replay where the candidate differs from the book in use; promote what works as the next version, record what failed. `--all` replays every base entry. |
| `lmreview book retain [--prs N ...] [--samples PR:c ...] [--reps N] [--covered] [--reviewer R]` | Re-run the rule check on the samples of covered / resolved points; a point not caught often enough for its tier goes back to `to_distill` (see severity tiers). |
| `lmreview book compress [--stage trim\|merge] [--repair]` | Make the book in use smaller as a candidate; `vet` keeps what loses no proven case. |
| `lmreview book init BOOK.jsonl [--note T]` | Start the state from a rulebook file as v0001 (an empty file: no entries). |
| `lmreview book prune [--apply]` | Free. Entries whose findings are mostly judged invalid on samples they were not written from (no test-split samples; `[prune]` bars) are listed; `--apply` retires them as a new version. |
| `lmreview book rollback vN` / `book discard` | Make vN the book in use again as a new version / drop the candidate. |
| `lmreview book requeue ID[:K] ... --why T` | Put needs_human / not_rulable points back to to_distill with fresh attempts, when what spoiled their attempts is fixed; the reason stays on the row and in log.jsonl (free). |

- `vet` promotes what works and drops or reverts the rest. A failed comment keeps its attempt (book,
  entries, why), and the next `distill` is told to write it differently. Its report goes to
  `reports/vet_<book>.md`.
- A sample is solved when all its comments are resolved.

### Shipping a new version

The default reviewer moves when `vet` promotes a version. For this checkout's repository, commit
`lmreview/state/` to ship it: reviewers pick it up when they upgrade. A watched repository uses its new
version from the next review on; with `--book-repo` the version is published before the first review that
cites it. `LMREVIEW_REVIEWER` overrides the reviewer on a machine.

### Environment variables

| Variable | Default |
| --- | --- |
| `LMREVIEW_GH_REPO` | the repository reviewed and learned from (`OWNER/NAME`); default LMCache/LMCache |
| `LMREVIEW_REPO` | its clone: the checkout's `data/LMCache`, else `~/.cache/lmreview/LMCache` |
| `LMREVIEW_VLLM` | the same pattern for `vllm` |
| `LMREVIEW_SANDBOX` | `/var/tmp/lmreview-<uid>/sandbox` (outside `$HOME` and `/tmp`, which the agent may not read). Must hold nothing the agent should not see. |
| `LMREVIEW_DATA` | the checkout's `data/`, else `~/.cache/lmreview/data` |
| `LMREVIEW_REVIEWER` | the validated default reviewer |
| `LMREVIEW_STATE` | the state directory (book, ledger, history); default `lmreview/state/` |
| `LMREVIEW_CONFIG` | a settings file merged on top of `lmreview/config.toml` |
| `LMREVIEW_PROMPTS` | the prompts directory; default `lmreview/prompts/` |
| `LMREVIEW_WATCH` | where `watch` keeps the homes; default `~/.cache/lmreview/watch/` |

`lmreview watch` sets the first seven for each repository it follows, pointing at its home.
