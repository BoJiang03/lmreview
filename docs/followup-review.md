# Follow-up review: a new head of a PR already reviewed

A later review of a PR is the first review, unchanged, plus what became of the earlier AI findings.
The first review is the case with no earlier findings: every step below that has no input is skipped.

```
new head of PR n
 ├─ ① first review, as is      main review + rule check (deep review if labeled); never sees earlier findings
 ├─ ② track earlier findings   one call: each open earlier finding + the author's replies in its thread
 │                              → fixed / open / disputed (kept, left to maintainers) / withdrawn (we were wrong)
 └─ ③ merge                    one grouping call over earlier (not fixed) + new findings:
                                a new finding that repeats an earlier one is not reported again
```

Why this shape:

- **① stays the reviewer that was learned and evaluated.** Its prompt and inputs are those of a first
  review, so the prompt id, the rulebook's evidence and the recall numbers still hold. Reviews of the same
  code are independent samples: a second one finds major+ problems the first missed (union of k reviews:
  60% of human major+ points at k=1, 66% at 2, 70% at 3). So ① does not see the earlier findings: it
  would follow them instead of looking on its own.
- **② tracks progress.** The author sees which findings are settled; a finding the author disputes is
  answered once (upheld or withdrawn), never argued again.
- **③ keeps a finding from being raised twice.** The new findings are then one set, shown as in a first
  review (by severity and team rule), wherever in the PR they are. (Until 2026-11-30 a step ④ set new
  minor/nit on lines unchanged since the last head apart as "folded"; old records' `folded` are shown with
  the other findings.)

## Data

- The earlier findings: the PR's last review record (`<out>.json`), whose `tracked` list carries every
  finding of every earlier round with its status (a record without `tracked`: its findings, all open).
- The author's replies: the review threads of our comments, one per blocker/major finding or finding citing
  a team rule, and one shared by the folded list of the other minor/nit (its replies go to each of them;
  a status change there gets no reply of its own: the summary's progress says it) (each carries `FINDING_MARK` with the
  finding id; the posted review id tells the round).
- What changed: `git diff -U0 <last reviewed head> <head>`, given to the tracking call (②) as
  `_followup/since_last_review.diff`.

## Output (`<out>.json`)

- `findings`: the new findings only (repeats removed).
- `followup`: earlier commits, each tracked finding's status and note, counts, cost.
- `tracked`: what the next round starts from (earlier ones with their status + this round's new ones).

Posting: the summary opens with the progress ("earlier: 6 fixed, 1 disputed"); a tracked finding whose
status changed gets one reply in its thread, and a fixed one's thread is resolved.

## Stopping (handoff.py)

A round is a review of a new PR diff (a push that only rebases is recorded, not reviewed). After each review:

| state | then |
|---|---|
| no blocker/major, new or still open (once) | review the same head once more: one clean review can be luck (the same head, reviewed twice, gave 2 majors once and 0 the other time) |
| the same, twice in a row | **ready**: handed to people |
| the author disputes a blocker/major the tracking still upholds | **disputed**: handed to people at once |
| a blocker/major still open after `max_rounds` (5) rounds | **limit**: handed to people |
| the PR may steer the AI review (prompt injection, `poison.py`: a pattern hit, or the model check run on a clean review finds text aimed at the reviewer; a failed check also blocks ready) | **suspect**: handed to people at once, with a warning in the review |
| otherwise | wait for the next push |

A handoff labels the PR `lmreview-ready` (ready) or `lmreview-needs-human` (disputed, limit, suspect); nothing else is
posted and no one is mentioned. After a handoff the PR is reviewed again only when labeled `lmreview-deep`.
