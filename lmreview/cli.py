"""Command line. State in lmreview/state/ (state.py); the learning steps are learn.py.

    review PR [--commit C]       review one PR as it is now (local output only)
    round PR ...                 learn from these samples: review, judge, distill + vet until settled,
                                 compress + vet when the book is over [compress] words
    status                       the book in use, candidate, ledger counts
    sync                         update the dataset from GitHub
    book STEP                    one step at a time: judge | distill | vet | compress | retain | prune,
                                 or move the state: init | rollback | discard
    watch add|set|run|review|... follow GitHub repositories: review their open PRs, learn from their reviews

A reviewer is named <prompt>[+<book>][@<effort>][-rc|-ro]; the default is the current prompt
(prompts/reviewer.md) with the book in use. Paid commands stop starting new LLM calls once
--max-cost is reached (0 = print the plan). Only `watch` with --post writes to GitHub.
"""

from __future__ import annotations

import argparse
import json
import sys

from .reviewer import DEFAULT_REVIEWER
from .config import get

EFFORTS = ["low", "medium", "high", "xhigh", "max"]


def _review_target(a: argparse.Namespace, argv: list[str] | None) -> int:
    """The PR number of `review`. When the PR (a link, or --repo) belongs to another repository than this
    state's, rerun the command in that repository's `watch` home (its own book, prompts and clone) and exit."""
    import re
    import subprocess
    from . import github
    m = re.fullmatch(r"(?:https?://)?github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)(?:[/?#].*)?", a.pr.strip())
    if not m and not a.pr.isdigit():
        sys.exit(f"not a PR number or link: {a.pr}")
    repo, n = (m[1], int(m[2])) if m else (a.repo, int(a.pr))
    repo = repo or a.repo
    here = f"{github.REPO_OWNER}/{github.REPO_NAME}"
    if not repo or repo.lower() == here.lower():
        return n
    from . import watch
    home = watch.home_of(repo)
    if not (home / "watch.json").exists():
        sys.exit(f"{repo} has no lmreview state yet: run `lmreview watch add {repo}` first (free; it sets up its "
                 f"own rulebook, prompts and clone), then review again")
    rest = list(argv if argv is not None else sys.argv[1:])
    rest = [x for i, x in enumerate(rest) if x != a.pr and x != "--repo" and (i == 0 or rest[i - 1] != "--repo")
            and not x.startswith("--repo=")]
    rest.insert(rest.index("review") + 1, str(n))
    sys.exit(subprocess.run([sys.executable, "-m", "lmreview", *rest], env=watch.env_for(home, watch.load(home)["repo"])).returncode)


def main(argv: list[str] | None = None) -> None:
    """Parse arguments and dispatch to the library."""
    ap = argparse.ArgumentParser(prog="lmreview", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sync", help="update the dataset from GitHub (free)").add_argument(
        "--since", help="ISO date/time; default: last sync")

    r = sub.add_parser("review", help="review one PR, or a local branch with --local, now (paid)")
    r.add_argument("pr", nargs="?", help="PR number, or its link (https://github.com/OWNER/NAME/pull/N): review it "
                   "as it is now (local output only); omit with --local")
    r.add_argument("--local", nargs="?", const=".", metavar="PATH", help="review a local branch that has no PR: "
                   "--commit (default HEAD) of the git checkout PATH (default: the current directory) against --base "
                   "(a ref or sha there; default: where it forked from the base branch)")
    r.add_argument("--repo", help="OWNER/NAME of the PR (default: the link's, else this state's repository); a "
                   "repository other than this state's must have been added with `lmreview watch add`")
    r.add_argument("--commit", help="with a PR: review this commit instead of the head")
    r.add_argument("--base", default="auto", help="what to review against: auto (default: when the PR is stacked on "
                   "another open PR of its author, only its own layer, since that PR's head; else the base branch), "
                   "branch (the whole diff against the base branch), a PR number (since that PR's head) or a commit")
    r.add_argument("--format", default="md", choices=["md", "json"])
    r.add_argument("--reviewer", default=DEFAULT_REVIEWER)
    r.add_argument("--out", help="also write the review to OUT.json and OUT.md")
    r.add_argument("--deep", type=int, default=1, metavar="N", help="deep review: up to N independent main reviews "
                   "(2 at once, then one more while the last added a new blocker/major), merged; each finding says how "
                   "many raised it")
    r.add_argument("--prior", metavar="REVIEW.json", help="the PR's last review record (an earlier head): a follow-up "
                   "review that also tracks its findings (fixed / open / disputed / withdrawn) and drops repeats "
                   "(docs/followup-review.md)")

    w = sub.add_parser("watch", help="follow GitHub repositories with the gh login: review open PRs when their head "
                                     "changes, learn from human reviews once they settle (paid; see lmreview/watch.py)")
    ws = w.add_subparsers(dest="action", required=True)
    wa = ws.add_parser("add", help="start watching OWNER/NAME: its own home, settings overlay and book (free)")
    wa.add_argument("repo")
    wa.add_argument("--since", help="collect PRs created from this date (YYYY-MM-DD); default today")
    wa.add_argument("--backfill", action="store_true", help="also learn from samples before now (from --since)")
    wa.add_argument("--book", help="rulebook .jsonl to start from (default: with the lmcache prompts, the LMCache "
                    "book in use; else no entries)")
    wa.add_argument("--prompts", default="auto", help="lmcache | generic | DIR with reviewer.md, rulecheck.md, rulepick.md; "
                    "auto (default): lmcache for the LMCache organization's repositories, else generic")
    for p_ in (wa, ws.add_parser("set", help="change the settings of a watched repository")):
        if p_ is not wa:
            p_.add_argument("repo")
        p_.add_argument("--review", action=argparse.BooleanOptionalAction, default=None, help="review open PRs")
        p_.add_argument("--learn", action=argparse.BooleanOptionalAction, default=None, help="learn from human reviews")
        p_.add_argument("--post", action=argparse.BooleanOptionalAction, default=None,
                        help="post each review as a PR comment from the gh account (default: off, local only)")
        p_.add_argument("--drafts", action=argparse.BooleanOptionalAction, default=None, help="also review draft PRs")
        p_.add_argument("--settle-hours", type=float, help="a sample of an open PR is learned once its commit is not the "
                        "head, or no human commented on it for this long (default 24)")
        p_.add_argument("--deep-label", help="a PR with this label gets a deep review (default lmreview-deep; '' = off)")
        p_.add_argument("--deep", type=int, help="main reviews of a deep review (default 5)")
        p_.add_argument("--max-reviews", type=int, help="reviews per cycle per repository, run at once (default 10)")
        p_.add_argument("--quiet-minutes", type=float, help="review a head only once the PR has had no new commit "
                        "for this long (default 30; asked reviews do not wait)")
        p_.add_argument("--max-rounds", type=int, help="rounds (new PR diffs) before a PR still holding a "
                        "blocker/major is handed to people (default 5; 0 = never)")
        p_.add_argument("--max-learn", type=int, help="samples per round per cycle (default 3)")
        p_.add_argument("--round-cost", type=float, help="cap ($) for each step of a round (default: round's own)")
        p_.add_argument("--book-repo", help="OWNER/NAME of a public repository to publish the rulebook to (branch "
                        "rulebooks), so posted reviews link their rules; '' = off")
        p_.add_argument("--from", dest="review_from", metavar="WHEN", help="cycles review PRs created from WHEN on: a "
                        "date (YYYY-MM-DD), an ISO time or 'now' (only new PRs); '' = any time (the default)")
        p_.add_argument("--to", dest="review_to", metavar="WHEN", help="... and created up to WHEN (a date: that day "
                        "included); '' = no end (the default: new PRs keep being reviewed)")
    wr = ws.add_parser("run", help="cycle: review + learn on every watched repository (or these)")
    wr.add_argument("repos", nargs="*")
    wr.add_argument("--once", action="store_true", help="one cycle, then exit")
    wr.add_argument("--interval", type=int, default=600, help="seconds between cycles (default 600)")
    wr.add_argument("--dry-run", action="store_true", help="list what would be reviewed and learned; no LLM calls, "
                    "nothing posted (sync still updates the local dataset)")
    wv = ws.add_parser("review", help="review chosen open PRs of a watched repository now, all at once (posted by its "
                                      "\"post\" setting; nothing learned; waits for a cycle of the watcher in progress)")
    wv.add_argument("repo")
    wn = wv.add_mutually_exclusive_group()
    wn.add_argument("--oldest", type=int, metavar="N", help="the N oldest by creation time (after --from/--to)")
    wn.add_argument("--newest", type=int, metavar="N", help="the N newest by creation time (after --from/--to)")
    wv.add_argument("--from", dest="created_from", metavar="WHEN",
                    help="created from WHEN on (a date YYYY-MM-DD or an ISO time), as `watch set --from`")
    wv.add_argument("--to", dest="created_to", metavar="WHEN", help="created up to WHEN (a date: that day included), "
                    "as `watch set --to`")
    wv.add_argument("--prs", type=int, nargs="+", help="just these PRs (instead of --oldest/--newest/--from/--to)")
    wv.add_argument("--again", action="store_true", help="also heads already reviewed (default: unreviewed heads only)")
    wv.add_argument("--dry-run", action="store_true", help="list what would be reviewed; nothing run or posted")
    wst = ws.add_parser("start", help="run the watcher in the background, detached from the terminal (log: <watch root>/watch.log)")
    wst.add_argument("repos", nargs="*")
    wst.add_argument("--interval", type=int, default=600, help="seconds between cycles (default 600)")
    ws.add_parser("stop", help="stop the background watcher")
    wt = ws.add_parser("retract", help="take back the AI reviews on a PR: delete their inline comments, "
                                       "replace the summary, minimize the review (GitHub cannot delete a submitted review)")
    wt.add_argument("repo")
    wt.add_argument("pr", type=int)
    wt.add_argument("--review", type=int, help="only this review id (default: every AI review on the PR)")
    wp = ws.add_parser("repost", help="post the saved review of a PR's head again, in the current format (no new review)")
    wp.add_argument("repo")
    wp.add_argument("pr", type=int)
    ws.add_parser("status", help="the background watcher, watched repositories and their progress (free)")

    o = sub.add_parser("round", help="review + judge + distill + vet on these samples, then compress + vet when the book is over [compress] words (paid)")
    o.add_argument("prs", nargs="+", help="PR numbers or PR:commit")
    o.add_argument("--review-cost", type=float, default=get("budget", "round")["review"])
    o.add_argument("--judge-cost", type=float, default=get("budget", "round")["judge"])
    o.add_argument("--confirm-cost", type=float, default=get("budget", "round")["confirm"],
                   help="second run of the samples with new misses, before distill (0 = plan; cached runs still count)")
    o.add_argument("--distill-cost", type=float, default=get("budget", "round")["distill"])
    o.add_argument("--vet-cost", type=float, default=get("budget", "round")["vet"])
    sub.add_parser("status", help="book in use, candidate, ledger counts (free)")
    bk = sub.add_parser("book", help="the learning steps one at a time, and moves of the state").add_subparsers(
        dest="step", required=True)
    j = bk.add_parser("judge", help="judge the current reviewer's runs and file the comments in the ledger (paid, cached)")
    j.add_argument("--prs", type=int, nargs="+")
    j.add_argument("--max-cost", type=float, default=get("budget", "judge"))
    d = bk.add_parser("distill", help="ledger to_distill comments -> candidate book (paid)")
    d.add_argument("--compress", action="store_true", help="run even with nothing to_distill, "
                   "to shrink the book (merge / generalize entries that ask for the same change)")
    d.add_argument("--prs", type=int, nargs="+", help="only these train PRs")
    d.add_argument("--limit", type=int, help="at most this many comments")
    d.add_argument("--effort", default=get("distill", "effort"), choices=EFFORTS)
    d.add_argument("--workers", type=int, default=4)
    d.add_argument("--max-cost", type=float, default=get("budget", "distill"), help="0 = print the plan and estimate only")
    v = bk.add_parser("vet", help="check the candidate before using it: generality flags, effect on its "
                                   "source comments, side effects on the base entries (paid; cached runs free)")
    v.add_argument("--reps", type=int, default=get("vet", "reps"))
    v.add_argument("--max-cost", type=float, default=get("budget", "vet"), help="0 = print the plan only")
    v.add_argument("--all", action="store_true", help="replay every base entry, not only the affected ones")
    cp = bk.add_parser("compress", help="make the book in use smaller (trim or merge) as a candidate; "
                                         "`lmreview book vet` keeps what loses no proven case (paid)")
    cp.add_argument("--max-cost", type=float, default=get("budget", "compress"), help="drafts, final texts, verify")
    cp.add_argument("--stage", choices=["trim", "merge"], default="merge",
                    help="trim: rewrite long entries shorter; merge: merge or regroup entries")
    cp.add_argument("--repair", action="store_true", help="rewrite only what vet undid on this stage's last candidate")
    rt = bk.add_parser("retain", help="re-review the samples of covered / resolved points with the production reviewer "
                        "([retain] reps runs) and send points not caught every time back to to_distill (paid, cached)")
    rt.add_argument("--prs", type=int, nargs="+")
    rt.add_argument("--samples", nargs="+", help="PR:commit8 (default: every sample of a learned point)")
    rt.add_argument("--reps", type=int, default=get("retain", "reps"))
    rt.add_argument("--covered", action="store_true", help="also check covered points (found without an entry); "
                    "needs a --reviewer with the main review, a rule check alone cannot find them")
    rt.add_argument("--reviewer", help="check with this reviewer's runs instead (same prompt and book; default: the rule check, -ro)")
    rt.add_argument("--max-cost", type=float, default=get("budget", "retain"))
    pr_ = bk.add_parser("prune", help="retire entries whose findings are mostly judged invalid on samples they "
                                       "were not written from ([prune] bars; free: reads judged runs)")
    pr_.add_argument("--apply", action="store_true", help="retire them as a new version (default: only list)")
    i = bk.add_parser("init", help="start the state as v0001 from a rulebook .jsonl (an empty file: no entries)")
    i.add_argument("book")
    i.add_argument("--note", default="")
    i.add_argument("--seeded-from", help="where the book comes from, when it is another repository's "
                   "(e.g. 'LMCache/LMCache v0036'); shown with the reviewer")
    bk.add_parser("rollback", help="make an earlier version the book in use, as a new version").add_argument(
        "version", help="e.g. v0001")
    bk.add_parser("discard", help="drop the candidate without vetting it")
    rq = bk.add_parser("requeue", help="put needs_human / not_rulable points back to to_distill with fresh attempts, "
                                       "when what spoiled their attempts is fixed (free; the next round learns them)")
    rq.add_argument("comments", nargs="+", help="point keys: <comment id> (all its parked points) or <comment id>:<k>")
    rq.add_argument("--why", required=True, help="why they are retried; kept on the row and in log.jsonl")

    a = ap.parse_args(argv)
    name = a.step if a.cmd == "book" else a.cmd
    if name in ("judge", "round", "retain") or (name in ("distill", "vet", "compress") and getattr(a, "max_cost", 1) > 0):
        from .config import Config
        from .progress import note, tee
        note(f"lmreview {' '.join(argv if argv is not None else sys.argv[1:])} | log: {tee(name, Config().data)}")
    if a.cmd == "watch":
        from . import watch
        keys = ("review", "learn", "post", "drafts", "settle_hours", "max_reviews", "quiet_minutes", "max_learn", "round_cost", "review_from", "review_to",
                "max_rounds",
                "book_repo", "deep_label", "deep")
        opts = {k: getattr(a, k) for k in keys if getattr(a, k, None) is not None}
        if opts.get("deep_label") == "":
            opts["deep_label"] = None
        if opts.get("book_repo") == "":
            opts["book_repo"] = None
        for k, end in (("review_from", False), ("review_to", True)):  # '' clears; a --to date includes that day
            if k in opts:
                opts[k] = (watch._iso(watch._now().replace(microsecond=0)) if opts[k] == "now"
                           else watch._bound(opts[k], end) if opts[k] else None)
        if a.action == "add":
            print(watch.add(a.repo, a.since, a.book, a.backfill, a.prompts, **opts))
        elif a.action == "set":
            print(watch.set_(a.repo, **opts))
        elif a.action == "run":
            watch.run(a.repos or None, a.once, a.interval, a.dry_run)
        elif a.action == "review":
            if a.prs and (a.oldest or a.newest or a.created_from or a.created_to):
                sys.exit("--prs takes no --oldest/--newest/--from/--to")
            print(watch.review_now(a.repo, a.oldest, a.newest, a.created_from, a.created_to, a.prs, a.again, a.dry_run))
        elif a.action == "start":
            print(watch.start(a.repos or None, a.interval))
        elif a.action == "stop":
            print(watch.stop())
        elif a.action == "retract":
            from .ghreview import retract
            print(retract(a.repo, a.pr, a.review))
        elif a.action == "repost":
            print(watch.repost(a.repo, a.pr))
        else:
            print(watch.status())
    elif a.cmd == "sync":
        from .sync import sync
        print(sync(a.since))
    elif a.cmd == "review":
        from .reviewer import review_pr, to_markdown
        if a.local is not None:
            if a.pr or a.prior:
                sys.exit("--local reviews a branch without a PR: give no PR number and no --prior")
            from .reviewer import review_local
            out = review_local(a.local, a.commit or "HEAD", a.reviewer, deep=a.deep,
                               base=None if a.base in ("auto", "branch") else a.base)
        else:
            if not a.pr:
                sys.exit("give a PR number or link, or --local for a branch without a PR")
            a.pr = _review_target(a, argv)
            prior = None
            if a.prior:
                from .followup import load_prior
                prior = load_prior(a.prior)
            out = review_pr(a.pr, a.commit, a.reviewer, deep=a.deep, prior=prior, base=a.base)
        md = to_markdown(out)
        if a.out and out["findings"] is not None:
            import pathlib
            from .reviewer import github_review
            pathlib.Path(a.out + ".json").write_text(json.dumps(out, indent=1))
            pathlib.Path(a.out + ".md").write_text(md)
            for name, inline in ((".ghreview.json", True), (".ghreview-flat.json", False)):  # flat: if GitHub refuses inline
                if out.get("pr"):  # a local branch has no PR to post on
                    pathlib.Path(a.out + name).write_text(json.dumps(github_review(out, inline), indent=1))
        print(json.dumps(out, indent=1) if a.format == "json" else md)
        if out["findings"] is None:
            sys.exit(1)
    elif a.cmd == "status":
        from .state import status
        print(status())
    elif a.cmd == "round":
        from .learn import round_
        print(round_(a.prs, a.review_cost, a.judge_cost, a.distill_cost, a.vet_cost, confirm_cost=a.confirm_cost))
    else:
        print(book(a))


def book(a: argparse.Namespace) -> str:
    """Run `lmreview book <step>`."""
    from . import learn, state
    if a.step == "judge":
        return learn.judge("train", set(a.prs or []) or None, a.max_cost)
    if a.step == "distill":
        return learn.distill_step(set(a.prs or []) or None, a.limit, a.effort, a.workers, a.max_cost, compress=a.compress)
    if a.step == "vet":
        return learn.vet_step(a.max_cost, a.reps, a.all)
    if a.step == "compress":
        return learn.compress_step(a.max_cost, stage=a.stage, repair=a.repair)
    if a.step == "retain":
        if a.covered and not a.reviewer:
            sys.exit("retain --covered needs --reviewer with the main review: a rule check alone cannot find covered points")
        return learn.retain_step(set(a.prs or []) or None, a.max_cost, a.reps, samples=set(a.samples or []) or None,
                                 reviewer=a.reviewer, statuses=("covered", "resolved") if a.covered else ("resolved",))
    if a.step == "prune":
        return learn.prune_step(a.apply)
    if a.step == "init":
        return f"book in use: {state.vname(state.init(a.book, a.note, a.seeded_from))}"
    if a.step == "rollback":
        return f"book in use: {state.vname(state.rollback(int(a.version.lstrip('v'))))}"
    if a.step == "requeue":
        keys = learn.requeue(a.comments, a.why)
        return f"requeued {len(keys)} points to to_distill: {', '.join(keys)}"
    return state.discard()

if __name__ == "__main__":
    main()
