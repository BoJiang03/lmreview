"""Follow-up review (docs/followup-review.md): a new head of a PR already reviewed gets the first review
unchanged, plus what became of the earlier AI findings: tracked (fixed / open / disputed / withdrawn, from
the code at the new head and the author's replies), merged with the new findings so none is raised twice,
and new minor/nit on lines not changed since the last reviewed head folded.

The first review is the case with no earlier record: nothing here runs.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess

from . import github, llm
from .history import AI_MARK
from .workspace import TOOLS, git_lock

STATUSES = ("open", "fixed", "disputed", "withdrawn")
CLOSED = ("fixed", "withdrawn")  # not checked again
FOLD = ("minor", "nit")  # folded when on lines the new head did not change

TRACK_PROMPT = """You are following up an AI review of pull request #{number}: {title}

The working directory holds the repository at the PR's new head commit {commit}. `PR.diff` is the PR's
whole diff. `_followup/since_last_review.diff` is what changed since {old}, the head the findings below were
last checked on (it may also hold base-branch changes if the PR was rebased).

Below are the earlier AI review findings still open, each with the PR author's replies in its review
thread, if any. Decide each from the code at this head (read it; a reply alone is not proof):
- "fixed": the problem no longer exists at this head (the code changed so it cannot happen, or the code
  it was about is gone).
- "open": the problem still exists as described, and nothing shows the finding wrong.
- "withdrawn": the finding was wrong: the code or the author's reply shows the problem does not occur, or
  it was a preference the author declined with a reason.
- "disputed": the author disagrees, but the code still shows the problem: it is kept and left to the
  maintainers.
Give a one-sentence "note" with the evidence (a file:line at this head, or what the reply showed). Do not
look for new problems. Answer with one ```json block covering every key:
{{"items": [{{"key": "...", "status": "fixed", "note": "..."}}, ...]}}

{items}"""

THREADS_Q = """query($o: String!, $n: String!, $pr: Int!, $after: String) {
  repository(owner: $o, name: $n) { pullRequest(number: $pr) {
    reviewThreads(first: 100, after: $after) { pageInfo { hasNextPage endCursor }
      nodes { id isResolved comments(first: 50) { nodes { body createdAt author { login } originalCommit { oid } } } } }
  } }
}"""
_MARK = re.compile(r"<!-- lmreview: finding (\S+) -->")


def tracked_of(prior: dict) -> list[dict]:
    """The findings a review record carries forward: its "tracked" list, or (a record made before
    follow-ups) its findings, all open.

    Returns:
        [{"key": "<commit8>:<finding id>", "finding", "commit", "status", "note"}].
    """
    if prior.get("tracked") is not None:
        return [dict(t) for t in prior["tracked"]]
    c = prior["commit"]
    return [{"key": f"{c[:8]}:{f.get('id') or k}", "finding": f, "commit": c, "status": "open", "note": ""}
            for k, f in enumerate((prior.get("findings") or []) + (prior.get("folded") or []), 1)]


def ai_threads(repo: str, pr: int) -> dict[str, dict]:
    """The review threads of our inline comments on PR `pr`, by tracked key "<commit8>:<finding id>" (the
    comment's commit and its FINDING_MARK).

    Returns:
        {key: {"thread": node id, "resolved": bool, "replies": [{"who", "at", "body"}] (not ours)}}.
    """
    owner, name = repo.split("/")
    out, after = {}, None
    while True:
        d = github.gh_graphql(THREADS_Q, o=owner, n=name, pr=pr, after=after)["repository"]["pullRequest"]["reviewThreads"]
        for t in d["nodes"]:
            cs = t["comments"]["nodes"]
            m = _MARK.search(cs[0].get("body") or "") if cs else None
            if not m or AI_MARK not in cs[0]["body"]:
                continue
            c = ((cs[0].get("originalCommit") or {}).get("oid") or "")[:8]
            out[f"{c}:{m.group(1)}"] = {
                "thread": t["id"], "resolved": t["isResolved"],
                "replies": [{"who": (x.get("author") or {}).get("login") or "?", "at": x["createdAt"], "body": x["body"]}
                            for x in cs[1:] if AI_MARK not in (x.get("body") or "")]}
        if not d["pageInfo"]["hasNextPage"]:
            return out
        after = d["pageInfo"]["endCursor"]


def _git(repo: pathlib.Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *a], capture_output=True, text=True, check=True).stdout


def since_diff(repo: pathlib.Path, old: str, new: str) -> str | None:
    """`git diff old new` (fetching `old` if the clone lacks it); None when it cannot be had."""
    try:
        if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{old}^{{commit}}"]).returncode:
            with git_lock(repo):
                _git(repo, "fetch", "-q", "origin", old)
        return _git(repo, "diff", "-U0", "-M", "--no-color", old, new)
    except subprocess.CalledProcessError:
        return None


def changed_lines(diff: str) -> dict[str, list[tuple[int, int]]]:
    """The new-side line ranges a `git diff -U0` changed, by path (a deletion marks the line it was at)."""
    out: dict[str, list[tuple[int, int]]] = {}
    path = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = None if line == "+++ /dev/null" else line[6:] if line.startswith("+++ b/") else line[4:]
            if path:
                out.setdefault(path, [])
        elif line.startswith("@@") and path:
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                a, n = int(m.group(1)), int(m.group(2) or 1)
                out[path].append((a, a + max(n, 1) - 1))
    return out


def on_changed(f: dict, ch: dict[str, list[tuple[int, int]]] | None) -> bool:
    """Whether finding `f` is about code changed since the last reviewed head: its primary location is in
    a changed range (a location without lines: its file changed). No diff known (`ch` None): True, so
    nothing is folded; a finding without a location: True."""
    if ch is None:
        return True
    locs = [l for l in f.get("locations") or [] if l.get("role", "primary") == "primary"]
    if not locs:
        return True
    for l in locs:
        rs = ch.get(l.get("path") or "")
        if rs is None:
            continue
        if not l.get("start") or l.get("side") == "old":
            return True
        s, e = l["start"], l.get("end") or l["start"]
        if any(a <= e and s <= b for a, b in rs):
            return True
    return False


def _item(t: dict, th: dict | None) -> str:
    f = t["finding"]
    loc = next((l for l in f.get("locations") or [] if l.get("role", "primary") == "primary"), None)
    where = f"{loc['path']}:{loc.get('start') or ''}" if loc else f.get("scope") or "pr"
    out = [f"## key {t['key']} ({f.get('severity')}, {where}, raised on {t['commit'][:8]}; "
           f"last status: {t['status']})", f"{f.get('title', '')}", str(f.get("body", ""))[:1500]]
    for x in (th or {}).get("replies") or []:
        out.append(f"> reply by {x['who']}: {x['body'][:1200]}")
    if not (th or {}).get("replies"):
        out.append("(no reply)")
    return "\n".join(out)


def track(wt: pathlib.Path, raw: dict, commit: str, old: str, todo: list[dict], threads: dict,
          effort: str) -> tuple[dict[str, dict], float, dict]:
    """One call that decides each open tracked finding at the new head (TRACK_PROMPT).

    Returns:
        ({key: {"status", "note"}} for the keys it answered with a known status, cost, usage).
    """
    p = TRACK_PROMPT.format(number=raw["number"], title=raw["title"], commit=commit[:10], old=old[:10],
                            items="\n\n".join(_item(t, threads.get(t["key"])) for t in todo))
    r = llm.run(p, effort, cwd=str(wt), tools=TOOLS)
    keys = {t["key"] for t in todo}
    got = {}
    for x in (llm.extract_json(r.get("text") or "") or {}).get("items") or []:
        if isinstance(x, dict) and x.get("key") in keys and x.get("status") in STATUSES:
            got[x["key"]] = {"status": x["status"], "note": str(x.get("note") or "")}
    return got, float(r.get("cost") or 0), r.get("usage") or {}


def follow_up(wt: pathlib.Path, raw: dict, r: dict, prior: dict, repo_path: pathlib.Path, repo: str,
              effort: str) -> dict:
    """Turn first review `r` of the PR's new head into a follow-up of review record `prior`: track the
    earlier findings, drop new ones that repeat them, fold new minor/nit on unchanged lines.

    Args:
        wt: the review's workspace (the new head), where the tracking call reads code.
        raw: the PR (github.fetch_pr), for its number and title.
        r: run_reviewer's result on the new head; its "findings" must not be None.
        prior: the PR's last review record (a review_pr result, as saved in <out>.json).
        repo_path: the clone, to diff the two heads.
        repo: OWNER/NAME, to read the review threads.
        effort: the tracking call's effort.

    Returns:
        `r` with "findings" (new, not repeated, not folded), "folded", "tracked" and "followup".
    """
    commit, old = r["commit"], prior["commit"]
    tracked = tracked_of(prior)
    for t in tracked:
        t["prev"] = t["status"]
    diff = since_diff(repo_path, old, commit)
    ch = changed_lines(diff) if diff is not None else None
    (wt / "_followup").mkdir(exist_ok=True)
    (wt / "_followup" / "since_last_review.diff").write_text(diff if diff is not None else
                                                              "(the earlier head could not be fetched)\n")
    errors, cost, usage = [], 0.0, []
    try:
        threads = ai_threads(repo, raw["number"])
    except Exception as e:  # noqa: BLE001  replies are a help, not a must
        threads = {}
        errors.append(f"threads: {e}")
    todo = [t for t in tracked if t["status"] not in CLOSED]
    if todo:
        try:
            got, c, u = track(wt, raw, commit, old, todo, threads, effort)
            cost += c
            usage.append(u)
            for t in todo:
                if t["key"] in got:
                    t.update(got[t["key"]], checked=commit)
        except Exception as e:  # noqa: BLE001  a failed call leaves the statuses as they were
            errors.append(f"track: {e}")
    # the same head reviewed again (a confirmation, a deep review): its finding ids restart (f1, rc.f1, ...), so
    # they are prefixed "r<n>." to keep keys and FINDING_MARKs (hence threads) apart from the earlier review's
    rev = max([int(t.get("rev") or 1) for t in tracked if t["commit"] == commit] or [0]) + 1
    new = [{**f, "id": f"r{rev}.{f.get('id') or k}"} if rev > 1 else f for k, f in enumerate(r["findings"], 1)]
    live = [t for t in tracked if t["status"] != "fixed"]  # a fixed one raised again is a new problem
    repeated: set[str] = set()
    if live and new:
        from .reviewer import merge_reviews  # noqa: PLC0415  reviewer imports this module
        merged, c, e = merge_reviews([[{**t["finding"], "id": t["key"]} for t in live], new])
        cost += c
        if e:
            errors.append(f"merge: {e}")
        by_key = {t["key"]: t for t in live}
        for g in merged:
            old_ = [s.split(".", 1)[1] for s in g["sources"] if s.startswith("1.")]
            nw = [s.split(".", 1)[1] for s in g["sources"] if s.startswith("2.")]
            if old_ and nw:
                repeated.update(nw)
                for k in old_:
                    by_key[k]["seen_again"] = by_key[k].get("seen_again", 0) + 1
    fresh = [f for k, f in enumerate(new, 1) if str(f.get("id") or k) not in repeated]
    folded = [f for f in fresh if f.get("severity") in FOLD and not on_changed(f, ch)]
    shown = [f for f in fresh if f not in folded]
    for t in tracked:
        th = threads.get(t["key"])
        if th:
            t["thread"], t["resolved"] = th["thread"], th["resolved"]
    counts = {s: sum(t["status"] == s for t in tracked) for s in STATUSES}
    follow = {"since": old, "earlier": sorted({t["commit"] for t in tracked}), "counts": counts,
              "repeats": len(repeated), "folded": len(folded), "changed_known": ch is not None, "cost": cost,
              "errors": errors,
              "items": [{k: t.get(k) for k in ("key", "commit", "status", "prev", "note", "thread", "resolved",
                                                "seen_again")} | {"title": t["finding"].get("title"),
                                                                  "severity": t["finding"].get("severity")}
                        for t in tracked]}
    carry = [{k: v for k, v in t.items() if k not in ("prev", "thread", "resolved", "checked")} for t in tracked]
    carry += [{"key": f"{commit[:8]}:{f.get('id') or k}", "finding": f, "commit": commit, "status": "open", "note": "",
               "rev": rev} for k, f in enumerate(shown + folded, 1)]
    return {**r, "findings": shown, "folded": folded, "tracked": carry, "followup": follow,
            "cost": float(r.get("cost") or 0) + cost, "usage": llm.add_usage(r.get("usage"), *usage)}


def progress_lines(r: dict, md: bool = True) -> list[str]:
    """The follow-up's summary for a review page or a GitHub review body: counts, then each earlier
    finding with its status and note. Empty for a first review."""
    fu = r.get("followup")
    if not fu:
        return []
    c = fu["counts"]
    head = (f"**Follow-up of the AI review of {', '.join(f'`{x[:10]}`' for x in fu['earlier'])}**: "
            + ", ".join(f"{c[s]} {s}" for s in STATUSES if c.get(s)) + ".")
    out = [head, ""]
    order = {s: i for i, s in enumerate(("open", "disputed", "fixed", "withdrawn"))}
    line = lambda it: (f"- **{it['status']}** [{it.get('severity')}] {it.get('title')}"  # noqa: E731
                       + (f": {it['note']}" if it.get("note") else ""))
    items = sorted(fu["items"], key=lambda x: order.get(x["status"], 9))
    live = [it for it in items if it["status"] not in CLOSED]  # still to act on: in view
    done = [it for it in items if it["status"] in CLOSED]      # settled: folded
    out += [line(it) for it in live]
    if done:
        label = ", ".join(f"{sum(it['status'] == s for it in done)} {s}" for s in ("fixed", "withdrawn")
                          if any(it["status"] == s for it in done))
        out += (["", ""] if live else []) + [f"<details><summary>{label}</summary>", ""] + [line(it) for it in done] \
            + ["", "</details>"]
    extra = []
    if fu.get("repeats"):
        extra.append(f"{fu['repeats']} new finding(s) repeated earlier ones and are not shown again")
    if fu.get("folded"):
        extra.append(f"{fu['folded']} new minor/nit finding(s) on lines unchanged since `{fu['since'][:10]}` are folded")
    if extra:
        out += ["", "; ".join(extra) + "."]
    return out + [""]


def thread_updates(r: dict) -> list[dict]:
    """What to say in the review threads of the earlier findings whose status this follow-up changed:
    fixed / withdrawn get a reply and the thread resolved, disputed a reply; open stays quiet.

    Returns:
        [{"thread", "body", "resolve"}].
    """
    from .ghreview import no_mentions
    fu, out = r.get("followup") or {}, []
    for it in fu.get("items") or []:
        if not it.get("thread") or it["status"] == it.get("prev") or it["status"] == "open":
            continue
        c8 = r["commit"][:8]
        text = {"fixed": f"Fixed in `{c8}`", "withdrawn": "Withdrawn: the finding was wrong",
                "disputed": f"Still holds at `{c8}`; left to the maintainers"}[it["status"]]
        out.append({"thread": it["thread"], "resolve": it["status"] in CLOSED and not it.get("resolved"),
                    "body": f"{AI_MARK}\n{text}" + (f": {no_mentions(it['note'])}" if it.get("note") else ".")})
    return out


def post_thread_updates(r: dict) -> list[str]:
    """Post thread_updates(r): a reply each, and resolve where asked. Returns what was done or failed."""
    done = []
    for u in thread_updates(r):
        try:
            github.gh_graphql("mutation($t: ID!, $b: String!) { addPullRequestReviewThreadReply(input: "
                              "{pullRequestReviewThreadId: $t, body: $b}) { comment { id } } }", t=u["thread"], b=u["body"])
            if u["resolve"]:
                github.gh_graphql("mutation($t: ID!) { resolveReviewThread(input: {threadId: $t}) "
                                  "{ thread { isResolved } } }", t=u["thread"])
            done.append(f"{u['thread']}: replied" + (", resolved" if u["resolve"] else ""))
        except Exception as e:  # noqa: BLE001  one thread failing does not stop the others
            done.append(f"{u['thread']}: FAILED {e}")
    return done


def load_prior(path: str) -> dict:
    """A saved review record (<out>.json)."""
    return json.loads(pathlib.Path(path).read_text())
