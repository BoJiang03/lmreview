"""The dataset `lmreview sync` builds from the raw PRs (<data>/raw/pr/*.json), in three steps:

1. fetch_commits: fetch every commit the reviews refer to (often force-pushed away) into the clone.
   GitHub serves unadvertised commits by SHA, so `git fetch origin <sha>` recovers them.
2. derive -> <data>/dataset/prs.jsonl (one row per PR: first human review, outcome, areas, split) and
   comments.jsonl (one row per review comment, human and bot, with `addressed` computed from git: the
   commented lines (+/- MARGIN, RIGHT side only) changed between the comment's commit and the final head).
3. build_samples -> <data>/dataset/samples.jsonl: one sample per (PR, commit a human reviewed).
   Gold = every human (non-author, non-bot) review on that commit: inline thread roots + substantive
   review bodies (PR conversation comments have no commit). History = the discussion visible before the
   first human review on that commit. The commit is the PR head the reviewer saw (history.commit_at): GitHub's
   commit for a review can be one pushed after it; comments whose head cannot be found are left out. A
   sample whose gold is only approving review bodies is "approval_only" (replays skip it by default).
"""

from __future__ import annotations

import collections
import json
import pathlib
import re
import subprocess

from .history import AI_MARK, commit_at, format_history
from .config import Config, get
from .github import REPO_NAME, REPO_OWNER

BATCH = 40  # commits per git fetch
# Manual comments (<state>/manual_comments.jsonl): review points a human raised outside GitHub (a Q&A review,
# a review of one's own PR), learned like any other gold. Their ids start here, far above GitHub's.
MANUAL_ID_BASE = 10**12
MANUAL_FIELDS = ("id", "pr", "commit", "path", "line", "author", "created", "body")


def manual_comments() -> list[dict]:
    """The state's manual comments, checked.

    Each row: id (>= MANUAL_ID_BASE), pr, commit (full sha), path, line (RIGHT side of that commit), author
    (who raised it), created (ISO time), body; optional line_lo, diff_hunk, note (where it came from).

    Raises:
        ValueError: If a row lacks a field or has an id below MANUAL_ID_BASE or a short commit.
    """
    from .state import STATE
    p = STATE / "manual_comments.jsonl"
    rows = [json.loads(l) for l in p.open() if l.strip()] if p.exists() else []
    for r in rows:
        if miss := [k for k in MANUAL_FIELDS if not r.get(k)]:
            raise ValueError(f"{p}: comment {r.get('id')} lacks {miss}")
        if int(r["id"]) < MANUAL_ID_BASE or len(r["commit"]) != 40:
            raise ValueError(f"{p}: comment {r['id']} needs an id >= {MANUAL_ID_BASE} and a full commit sha")
    return rows


def have(repo: pathlib.Path, oid: str) -> bool:
    """True if the commit exists in the local clone."""
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{oid}^{{commit}}"],
                          capture_output=True).returncode == 0


def wanted(raw: pathlib.Path) -> set[str]:
    """All commit oids referenced by raw PRs: heads, review commits, comment commits."""
    oids: set[str] = set()
    for f in raw.glob("*.json"):
        pr = json.loads(f.read_text())
        oids.add(pr["headRefOid"])
        for r in pr["reviews"]["nodes"]:
            if r.get("commit"):
                oids.add(r["commit"]["oid"])
        for t in pr["reviewThreads"]["nodes"]:
            for c in t["comments"]["nodes"]:
                for k in ("commit", "originalCommit"):
                    if c.get(k):
                        oids.add(c[k]["oid"])
    return oids | {m["commit"] for m in manual_comments()}


def fetch_commits(cfg: Config) -> None:
    """Fetch missing commits in batches; report what could not be recovered."""
    missing = sorted(o for o in wanted(cfg.data / "raw" / "pr") if not have(cfg.repo, o))
    print(f"missing before: {len(missing)}", flush=True)
    for i in range(0, len(missing), BATCH):
        chunk = missing[i:i + BATCH]
        p = subprocess.run(["git", "-C", str(cfg.repo), "fetch", "-q", "origin", *chunk],
                           capture_output=True, text=True)
        if p.returncode != 0:  # one bad sha fails the batch; retry one by one
            for o in chunk:
                subprocess.run(["git", "-C", str(cfg.repo), "fetch", "-q", "origin", o],
                               capture_output=True)
        print(f"  {min(i + BATCH, len(missing))}/{len(missing)}", flush=True)
    still = [o for o in missing if not have(cfg.repo, o)]
    (cfg.data / "unrecoverable_commits.txt").write_text("\n".join(still))
    print(f"unrecoverable: {len(still)}")


PR_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}/pull"
MARGIN = 3

AI_BOTS = {"gemini-code-assist", "copilot-pull-request-reviewer", "Copilot", "cursor",
           "chatgpt-codex-connector", "claude", "coderabbitai", "github-advanced-security"}

# Ordered: first matching prefix wins.
AREAS = [
    ("lmcache/integration/", "vllm-integration"),
    ("lmcache/v1/multiprocess/", "mp"),
    ("lmcache/v1/mp_coordinator/", "mp"),
    ("lmcache/v1/mp_observability/", "observability"),
    ("lmcache/v1/distributed/", "distributed"),
    ("lmcache/v1/gpu_connector/", "gpu-connector"),
    ("csrc/", "kernels"),
    ("rust/", "kernels"),
    ("lmcache/v1/storage_backend/", "storage"),
    ("lmcache/storage_backend/", "storage"),
    ("lmcache/inprocess/", "inprocess"),
    ("lmcache/v1/cache_engine.py", "inprocess"),
    ("lmcache/v1/platform/", "platform"),
    ("lmcache/v1/memory", "memory"),
    ("lmcache/cli/", "cli"),
    ("lmcache/", "core-other"),
    ("tests/", "tests"),
    ("docs/", "docs"),
    (".github/", "ci-build"),
    (".buildkite/", "ci-build"),
    ("docker/", "ci-build"),
    ("operator/", "operator"),
    ("setup", "ci-build"),
    ("pyproject", "ci-build"),
    ("requirements/", "ci-build"),
    ("examples/", "examples"),
    ("benchmarks/", "examples"),
]


def area_of(path: str) -> str:
    """Map a repo path to a coarse review area."""
    if path.endswith((".md", ".rst")):
        return "docs"
    for prefix, area in AREAS:
        if path.startswith(prefix):
            return area
    return "other"


def login(node: dict | None) -> str:
    """Return the author's login, or '' for deleted users."""
    return ((node or {}).get("author") or {}).get("login") or ""


def is_bot(node: dict) -> bool:
    """True if the author is a bot account."""
    a = node.get("author") or {}
    lg = a.get("login") or ""
    return (a.get("__typename") == "Bot" or lg.endswith("[bot]") or lg in AI_BOTS
            or AI_MARK in (node.get("body") or ""))  # posted by `lmreview watch --post`


def bot_name(lg: str) -> str:
    """Normalize bot logins (strip the [bot] suffix)."""
    return lg.removesuffix("[bot]")


def split_of(created: str, pr: int | None = None) -> str:
    """Time-based split by PR creation date (UTC); the dates are [dataset] in config.toml.
    PRs listed in [dataset] train_prs are train whatever their date (learned from on purpose)."""
    if pr is not None and pr in (get("dataset", "train_prs") or []):
        return "train"
    d = created[:10]
    if d < get("dataset", "train_before"):
        return "train"
    if d < get("dataset", "test_before"):
        return "test"
    return str(get("dataset", "after"))


def git(repo: pathlib.Path, *args: str) -> subprocess.CompletedProcess:
    """Run git in the repository clone."""
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)


_have: dict[str, bool] = {}


def have_commit(repo: pathlib.Path, oid: str) -> bool:
    """True if the commit exists locally."""
    if oid not in _have:
        _have[oid] = git(repo, "cat-file", "-e", f"{oid}^{{commit}}").returncode == 0
    return _have[oid]


HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@", re.M)


def lines_changed(repo: pathlib.Path, c0: str, head: str, path: str, lo: int, hi: int) -> tuple[bool | None, str]:
    """Whether lines [lo, hi] of `path` at c0 were changed by head.

    Returns:
        (changed, reason). changed is None when it cannot be determined.
    """
    if c0 == head:
        return False, "no-later-commits"
    if not (have_commit(repo, c0) and have_commit(repo, head)):
        return None, "commit-missing"
    p = git(repo, "diff", "-U0", "-M", c0, head, "--", path)
    if p.returncode != 0:
        return None, "diff-failed"
    if not p.stdout.strip():
        return False, "file-unchanged"
    if "\ndeleted file mode" in p.stdout or p.stdout.startswith("deleted file mode"):
        return True, "file-deleted"
    for m in HUNK.finditer(p.stdout):
        a = int(m.group(1))
        b = 1 if m.group(2) is None else int(m.group(2))
        old_lo, old_hi = (a, a + 1) if b == 0 else (a, a + b - 1)
        if old_lo <= hi + MARGIN and old_hi >= lo - MARGIN:
            return True, "lines-changed"
    return False, "file-changed-elsewhere"


def first_human_review(pr: dict, author: str) -> dict | None:
    """Earliest review activity by a human other than the PR author."""
    events = []
    for r in pr["reviews"]["nodes"]:
        if login(r) and login(r) != author and not is_bot(r) and r.get("submittedAt"):
            events.append((r["submittedAt"], (r.get("commit") or {}).get("oid"), login(r), r["state"]))
    for t in pr["reviewThreads"]["nodes"]:
        for c in t["comments"]["nodes"]:
            if login(c) and login(c) != author and not is_bot(c):
                events.append((c["createdAt"], (c.get("originalCommit") or {}).get("oid"), login(c), "INLINE"))
    if not events:
        return None
    t, oid, who, state = min(events)
    return {"time": t, "commit": oid, "reviewer": who, "state": state}


def derive(cfg: Config) -> None:
    """Build prs.jsonl and comments.jsonl from <data>/raw/pr/*.json."""
    RAW, OUT = cfg.data / "raw" / "pr", cfg.data / "dataset"
    OUT.mkdir(parents=True, exist_ok=True)
    prs_out, cm_out = [], []
    for f in sorted(RAW.glob("*.json"), key=lambda p: int(p.stem)):
        pr = json.loads(f.read_text())
        n, author = pr["number"], login(pr)
        head = pr["headRefOid"]
        files = [x["path"] for x in pr["files"]["nodes"]]
        commits = [c["commit"] for c in pr["commits"]["nodes"]]
        fhr = first_human_review(pr, author)
        human_states = [r["state"] for r in pr["reviews"]["nodes"]
                        if login(r) != author and not is_bot(r)]
        truncated = [k for k in ("files", "commits", "reviews", "reviewThreads", "comments")
                     if pr[k].get("pageInfo", {}).get("hasNextPage")]
        prs_out.append({
            "pr": n, "title": pr["title"], "author": author, "state": pr["state"],
            "created": pr["createdAt"], "merged": pr["mergedAt"], "closed": pr["closedAt"],
            "split": split_of(pr["createdAt"], n), "head": head, "base": pr["baseRefName"],
            "files": files, "areas": sorted({area_of(p) for p in files}),
            "additions": pr["additions"], "deletions": pr["deletions"],
            "n_commits": pr["commits"]["totalCount"],
            "has_merge_commits": any(c["parents"]["totalCount"] > 1 for c in commits),
            "first_human_review": fhr,
            "human_review_states": human_states,
            "human_changes_requested": "CHANGES_REQUESTED" in human_states,
            "truncated": truncated,
            "cross_refs": [x["source"] for x in pr["timelineItems"]["nodes"] if x.get("source")],
        })

        # Inline threads: one row per thread root, replies summarized.
        for t in pr["reviewThreads"]["nodes"]:
            cs = t["comments"]["nodes"]
            if not cs:
                continue
            root, replies = cs[0], cs[1:]
            lo = root.get("originalStartLine") or root.get("originalLine")
            hi = root.get("originalLine") or lo
            c0 = (root.get("originalCommit") or {}).get("oid")
            side = t.get("diffSide")
            if side == "RIGHT" and lo and c0:
                addressed, why = lines_changed(cfg.repo, c0, head, root["path"], lo, hi)
            else:
                addressed, why = None, f"side={side}" if side != "RIGHT" else "no-line"
            lg = login(root)
            cm_out.append({
                "pr": n, "id": root["databaseId"], "kind": "inline", "author": lg,
                "is_bot": is_bot(root), "bot": bot_name(lg) if is_bot(root) else None,
                "is_pr_author": lg == author, "created": root["createdAt"],
                "path": root["path"], "area": area_of(root["path"]), "side": side,
                "line_lo": lo, "line_hi": hi, "commit": c0,
                "is_first_review_commit": bool(fhr and c0 == fhr["commit"]),
                "body": root["body"], "diff_hunk": root["diffHunk"],
                "review_state": (root.get("pullRequestReview") or {}).get("state"),
                "thread_resolved": t["isResolved"], "thread_outdated": t["isOutdated"],
                "n_replies": len(replies),
                "pr_author_replied": any(login(r) == author for r in replies),
                "replies": [{"author": login(r), "body": r["body"][:500]} for r in replies[:5]],
                "addressed": addressed, "addressed_reason": why,
                "url": f"{PR_URL}/{n}#discussion_r{root['databaseId']}",
            })
        # Review summary bodies and PR conversation comments (no line anchor).
        for r in pr["reviews"]["nodes"]:
            if (r.get("body") or "").strip():
                lg = login(r)
                cm_out.append({
                    "pr": n, "id": r["databaseId"], "kind": "review_body", "author": lg,
                    "is_bot": is_bot(r), "bot": bot_name(lg) if is_bot(r) else None,
                    "is_pr_author": lg == author, "created": r.get("submittedAt"),
                    "review_state": r["state"], "commit": (r.get("commit") or {}).get("oid"),
                    "body": r["body"],
                    "url": f"{PR_URL}/{n}#pullrequestreview-{r['databaseId']}",
                })
        for c in pr["comments"]["nodes"]:
            lg = login(c)
            cm_out.append({
                "pr": n, "id": c["databaseId"], "kind": "pr_comment", "author": lg,
                "is_bot": is_bot(c), "bot": bot_name(lg) if is_bot(c) else None,
                "is_pr_author": lg == author, "created": c["createdAt"], "body": c["body"],
                "url": f"{PR_URL}/{n}#issuecomment-{c['databaseId']}",
            })

    heads = {r["pr"]: r["head"] for r in prs_out}
    for m in manual_comments():
        n, lo, hi = int(m["pr"]), int(m.get("line_lo") or m["line"]), int(m["line"])
        if n not in heads:
            raise ValueError(f"manual comment {m['id']}: PR {n} is not in {RAW}")
        addressed, why = lines_changed(cfg.repo, m["commit"], heads[n], m["path"], lo, hi)
        cm_out.append({
            "pr": n, "id": int(m["id"]), "kind": "inline", "source": "manual", "author": m["author"],
            "is_bot": False, "bot": None, "is_pr_author": False,  # raised as a reviewer, even on one's own PR
            "created": m["created"], "path": m["path"], "area": area_of(m["path"]), "side": "RIGHT",
            "line_lo": lo, "line_hi": hi, "commit": m["commit"], "is_first_review_commit": False,
            "body": m["body"], "diff_hunk": m.get("diff_hunk") or "", "review_state": "COMMENTED",
            "thread_resolved": False, "thread_outdated": False, "n_replies": 0, "pr_author_replied": False,
            "replies": [], "addressed": addressed, "addressed_reason": why, "note": m.get("note") or "",
            "url": f"{PR_URL}/{n}/files/{m['commit']}#manual-{m['id']}",
        })

    (OUT / "prs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in prs_out))
    (OUT / "comments.jsonl").write_text("".join(json.dumps(r) + "\n" for r in cm_out))
    missing = sorted({c["commit"] for c in cm_out
                      if c.get("addressed_reason") == "commit-missing" and c.get("commit")})
    (OUT / "missing_commits.txt").write_text("\n".join(missing))
    print(f"prs={len(prs_out)} comments={len(cm_out)} missing_commits={len(missing)}")
    print("addressed reasons:", collections.Counter(
        c["addressed_reason"] for c in cm_out if c["kind"] == "inline").most_common())


MIN_BODY = 80  # a review body alone counts as gold only if it says something


def history(raw_dir: pathlib.Path, pr: int, before: str) -> str:
    """Discussion of `pr` strictly before `before` (ISO time)."""
    return format_history(json.loads((raw_dir / f"{pr}.json").read_text()), before)


def build_samples(cfg: Config) -> None:
    """Write samples.jsonl."""
    DS, RAW = cfg.data / "dataset", cfg.data / "raw" / "pr"
    prs = {json.loads(l)["pr"]: json.loads(l) for l in (DS / "prs.jsonl").open()}
    cs = [json.loads(l) for l in (DS / "comments.jsonl").open()]
    repo, raws = str(cfg.repo), {}
    by: dict[tuple[int, str], list[dict]] = collections.defaultdict(list)
    moved = lost = 0
    for c in cs:
        if c["is_bot"] or c["is_pr_author"] or not c["author"] or not c.get("commit"):
            continue
        if c["kind"] == "inline" or (c["kind"] == "review_body" and len(c["body"].strip()) >= MIN_BODY):
            raw = raws.get(c["pr"]) or raws.setdefault(c["pr"], json.loads((RAW / f"{c['pr']}.json").read_text()))
            # A manual comment names the commit it is about; GitHub's review commit needs no correcting there.
            seen = c["commit"] if c.get("source") == "manual" else commit_at(raw, c["created"], c["commit"], repo)
            if seen is None:
                lost += 1
                continue
            moved += seen != c["commit"]
            by[(c["pr"], seen)].append(c)
    out = []
    for (pr, commit), g in sorted(by.items()):
        t0 = min(c["created"] for c in g)
        out.append({"pr": pr, "commit": commit, "split": prs[pr]["split"], "time": t0,
                    "reviewers": sorted({c["author"] for c in g}),
                    "gold_ids": [c["id"] for c in g], "history": history(RAW, pr, t0),
                    "approval_only": all(c["kind"] == "review_body" and c["review_state"] == "APPROVED" for c in g)})
    (DS / "samples.jsonl").write_text("".join(json.dumps(s) + "\n" for s in out))
    cnt = collections.Counter(s["split"] for s in out)
    print(f"samples: {dict(cnt)}; with history: {sum(bool(s['history']) for s in out)}; "
          f"approval only: {sum(s['approval_only'] for s in out)}; gold comments moved to the head "
          f"seen at review time: {moved}, left out (head not found): {lost}")
