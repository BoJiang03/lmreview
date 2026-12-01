"""`lmreview watch` (watch.py): what gets reviewed, what gets learned, how steps are invoked.
Synthetic homes in a temp dir; `gh` and the lmreview subprocesses are stubbed: no LLM, no GitHub.

Run: python3 tests/test_watch.py (or pytest)."""

from __future__ import annotations

import datetime as dt
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from lmreview import ghreview, watch  # noqa: E402

watch.patch_id = lambda home, repo, n, head=None: None  # no GitHub: every head is reviewed

TMP = pathlib.Path(os.environ.get("CLAUDE_JOB_DIR", tempfile.gettempdir())) / "tmp"
NOW = dt.datetime(2026, 11, 27, 12, tzinfo=dt.timezone.utc)


def new_home(**settings: object) -> tuple[pathlib.Path, dict]:
    TMP.mkdir(parents=True, exist_ok=True)
    home = pathlib.Path(tempfile.mkdtemp(prefix="lmr-watch-", dir=TMP))
    w = {"repo": "o/r", "branch": "main", "since": "2026-11-20", "learn_from": "2026-11-20T00:00:00Z",
         "added": "2026-11-20T00:00:00Z", "settings": {**watch.DEFAULTS, **settings}, "reviewed": {},
         "learned": {}, "spent": {"review": 0.0, "learn": 0.0}, "cycles": 0, "last_cycle": None}
    watch.save(home, w)
    return home, watch.load(home)


def pr(n: int, head: str, draft: bool = False, bot: bool = False, updated: str = "2026-11-26T00:00:00Z",
       created: str = "2026-11-20T00:00:00Z") -> dict:
    return {"number": n, "title": f"pr {n}", "isDraft": draft, "headRefOid": head, "updatedAt": updated,
            "createdAt": created,
            "baseRefName": "main", "author": {"login": "x[bot]" if bot else "alice", "__typename": "User"}}


def test_to_review() -> None:
    _, w = new_home()
    w["reviewed"] = {"1": {"commit": "a" * 40, "ok": True},                 # same head, done
                     "2": {"commit": "b" * 40, "ok": True},                 # pushed since
                     "3": {"commit": "c" * 40, "ok": False, "fails": 3},    # gave up on this head
                     "4": {"commit": "d" * 40, "ok": False, "fails": 1}}    # retry
    prs = [pr(1, "a" * 40), pr(2, "B" * 40, created="2026-11-19T00:00:00Z"), pr(3, "c" * 40), pr(4, "d" * 40),
           pr(5, "e" * 40, draft=True), pr(6, "f" * 40, bot=True), pr(7, "g" * 40, created="2026-11-18T00:00:00Z")]
    assert [p["number"] for p in watch.to_review(w, prs)] == [7, 2, 4]  # oldest created first
    assert [p["number"] for p in watch.to_review(w, prs, again=True)] == [7, 2, 1, 3, 4]
    w["settings"]["drafts"] = True
    assert 5 in [p["number"] for p in watch.to_review(w, prs)]


def test_cycle_range() -> None:
    """A cycle reviews the settings' creation range."""
    home, w = new_home(review_from="2026-11-19T00:00:00Z", review_to=None, max_reviews=1)
    prs = [pr(1, "1" * 40, created="2026-11-18T00:00:00Z"), pr(2, "2" * 40, created="2026-11-19T00:00:00Z"),
           pr(3, "3" * 40, created="2026-11-21T00:00:00Z")]
    s = w["settings"]
    assert [p["number"] for p in watch.pick_prs(w, prs, lo=s["review_from"], hi=s["review_to"])] == [2, 3]
    watch.open_prs = lambda repo: prs
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 0.1, "findings": []})
    out = watch.cycle(home)
    assert [c[1] for c in calls if c[0] == "review"] == ["2"] and "created 2026-11-19" in out, out


def put_dataset(home: pathlib.Path, prs: list[dict], comments: list[dict], samples: list[dict]) -> None:
    ds = home / "data" / "dataset"
    ds.mkdir(parents=True)
    for name, rows in (("prs", prs), ("comments", comments), ("samples", samples)):
        (ds / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def sample(n: int, commit: str, t: str, gold: list[int], split: str = "train", approval: bool = False) -> dict:
    return {"pr": n, "commit": commit, "split": split, "time": t, "gold_ids": gold, "approval_only": approval}


def test_to_learn() -> None:
    home, w = new_home(settle_hours=24)
    put_dataset(home,
                prs=[{"pr": 1, "state": "MERGED", "head": "h1"}, {"pr": 2, "state": "OPEN", "head": "c2new"},
                     {"pr": 3, "state": "OPEN", "head": "c3"}, {"pr": 4, "state": "OPEN", "head": "c4"}],
                comments=[{"id": 10, "created": "2026-11-21T00:00:00Z"}, {"id": 20, "created": "2026-11-27T11:00:00Z"},
                          {"id": 30, "created": "2026-11-27T11:00:00Z"}, {"id": 31, "created": "2026-11-21T00:00:00Z"},
                          {"id": 40, "created": "2026-11-25T00:00:00Z"}],
                samples=[sample(1, "c1aaaaaaaa", "2026-11-21T00:00:00Z", [10]),       # merged: settled
                         sample(2, "c2oldaaaaa", "2026-11-27T11:00:00Z", [20]),       # head moved on: settled
                         sample(3, "c3", "2026-11-21T00:00:00Z", [31, 30]),           # open head, comment 1h ago
                         sample(4, "c4", "2026-11-25T00:00:00Z", [40]),               # open head, quiet for 2 days
                         sample(5, "c5", "2026-11-10T00:00:00Z", [40]),               # before learn_from
                         sample(6, "c6", "2026-11-22T00:00:00Z", [40], approval=True),
                         sample(7, "c7", "2026-11-22T00:00:00Z", [40], split="test")])
    w["learned"]["1:c1aaaaaa"] = {"at": "x"}
    got, skipped = watch.to_learn(home, w, NOW)
    assert [s["pr"] for s in got] == [4, 2], got
    assert skipped == {"not settled": 1, "before learn_from": 2, "approval only": 1}, skipped


def fake_lmreview(calls: list, code: int = 0, out: str = "", write: dict | None = None):
    def run(home, repo, args, log):
        calls.append(args)
        if write and "--out" in args:
            p = pathlib.Path(args[args.index("--out") + 1])
            p.with_suffix(".json").write_text(json.dumps(write))
            p.with_suffix(".md").write_text("# review\n")
        return code, out
    return run


def test_review_one_and_learn() -> None:
    home, w = new_home(round_cost=5.0)
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 3.5, "findings": [{}, {}]})
    line = watch.review_one(home, w, pr(9, "9" * 40), post=False)
    assert calls[-1][:4] == ["review", "9", "--commit", "9" * 40], calls
    assert w["reviewed"]["9"]["ok"] and w["reviewed"]["9"]["findings"] == 2 and w["spent"]["review"] == 3.5, line

    watch.lmreview = fake_lmreview(calls, code=1, out="boom\n")
    for k in range(1, 4):
        watch.review_one(home, w, pr(8, "8" * 40), post=False)
        assert w["reviewed"]["8"]["fails"] == k
    assert watch.to_review(w, [pr(8, "8" * 40)]) == []  # given up on this head
    assert watch.to_review(w, [pr(8, "7" * 40)]) != []  # a new push is tried again

    watch.lmreview = fake_lmreview(calls, out="...\nround total: $12.50\n\nbook in use: v0003\n")
    line = watch.learn(home, w, [sample(4, "c4cccccccc", "t", [1])])
    assert calls[-1][:2] == ["round", "4:c4cccccc"] and calls[-1].count("5.0") == len(watch.ROUND_COST), calls[-1]
    assert "4:c4cccccc" in w["learned"] and w["spent"]["learn"] == 12.5 and "v0003" in line, line

    watch.lmreview = fake_lmreview(calls, code=2, out="round total: $1.00\n")
    watch.learn(home, w, [sample(5, "c5cccccccc", "t", [1])])
    assert "5:c5cccccc" not in w["learned"]  # a failed round is tried again next cycle


def test_split_overlay() -> None:
    """A home's overlay makes PRs from `since` on train, and dataset.split_of follows the settings."""
    TMP.mkdir(parents=True, exist_ok=True)
    cfg = pathlib.Path(tempfile.mkdtemp(prefix="lmr-cfg-", dir=TMP)) / "config.toml"
    cfg.write_text(watch.overlay("main", "2026-11-20"))
    code = ("from lmreview import dataset; "
            "print(dataset.split_of('2026-11-19T00:00:00Z'), dataset.split_of('2026-11-21T00:00:00Z'))")
    env = {**os.environ, "LMREVIEW_CONFIG": str(cfg), "LMREVIEW_DATA": str(cfg.parent), "LMREVIEW_REPO": str(cfg.parent)}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.split()[1] == "train", out.stdout + out.stderr  # (earlier PRs are not collected: start)
    env.pop("LMREVIEW_CONFIG")  # the defaults keep the LMCache splits
    out = subprocess.run([sys.executable, "-c", code.replace("2026-11-19", "2026-08-01")], cwd=ROOT, env=env,
                         capture_output=True, text=True)
    assert out.stdout.split() == ["train", "new"], out.stdout + out.stderr


def test_generic_project() -> None:
    """Another project: its prompts render, its overlay parses, and every prompt names it, not LMCache."""
    home, _ = new_home()
    watch.render_prompts(watch.GENERIC, home / "prompts", "Foo", 'a "web" framework')
    (home / "config.toml").write_text(watch.overlay("main", "2026-11-20", ("Foo", 'a "web" framework'), home / "prompts"))
    for f, keys in (("reviewer.md", ("number", "title", "body")), ("rulecheck.md", ("number", "title", "body", "context", "rule_ids")),
                    ("rulepick.md", ("number", "title", "context", "rule_ids"))):
        text = (home / "prompts" / f).read_text().format(**{k: "X" for k in keys})
        assert "@" not in text.replace("@{", "") and "LMCache" not in text and "lmcache" not in text, f
    assert 'of Foo (a "web" framework).' in (home / "prompts" / "reviewer.md").read_text()
    code = ("import sys; sys.path.insert(0, '.'); from lmreview import config, state, distill, reviewer, config; "
            "print(config.PROMPTS, state.prompt_id(), config.get('project', 'name'), "
            "any('LMCache' in v for m in (distill, reviewer) for k, v in vars(m).items() if k.isupper() and isinstance(v, str)))")
    env = {**os.environ, **watch.env_for(home, "o/r")}
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    path, pid, name, left = out.stdout.split()
    env.pop("LMREVIEW_CONFIG")
    base = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True).stdout.split()
    assert (path, name, left) == (str(home / "prompts"), "Foo", "False") and pid != base[1], (out.stdout, out.stderr, base)


def test_book_label() -> None:
    """A seeded book is v0001 of its own repository, and its label says where it came from."""
    home, _ = new_home()
    seed = home / "seed.jsonl"
    seed.write_text('{"id": "a", "when": "w", "expect": "e"}\n')
    (home / "config.toml").write_text(watch.overlay("main", "2026-11-20"))
    code = ("import sys; sys.path.insert(0, '.'); from lmreview import state; "
            "n = state.init(sys.argv[1], 'x', 'LMCache/LMCache v0036'); print(state.vname(n)); print(state.book_label('v0001')); "
            "print(state.book_seed())")
    env = {**os.environ, **watch.env_for(home, "LMCache/LMCache_inprocess")}
    out = subprocess.run([sys.executable, "-c", code, str(seed)], cwd=ROOT, env=env, capture_output=True, text=True)
    assert out.stdout.splitlines() == ["v0001", "LMCache/LMCache_inprocess v0001", "LMCache/LMCache v0036"], \
        out.stdout + out.stderr


DIFF = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -10,4 +10,5 @@ def f():
 ctx10
-old11
+new11
+new12
 ctx13
 ctx14
@@ -40,2 +41,3 @@ def g():
 ctx41
+new42
 ctx43
diff --git a/old.py b/new.py
similarity index 90%
rename from old.py
rename to new.py
--- a/old.py
+++ b/new.py
@@ -1,1 +1,1 @@
-x
+y
"""


def test_ghreview() -> None:
    from lmreview.history import AI_MARK
    from lmreview.schema import parse_findings
    lines = ghreview.commentable(DIFF)
    assert sorted(lines[("a.py", "RIGHT")]) == [10, 11, 12, 13, 14, 41, 42, 43]
    assert sorted(lines[("a.py", "LEFT")]) == [10, 11, 12, 13, 40, 41]
    assert lines[("new.py", "RIGHT")] == {1: 3} and lines[("old.py", "LEFT")] == {1: 3}
    L = lambda **k: ghreview.Location(**{"path": "a.py", **k})  # noqa: E731
    assert ghreview.anchor(L(start=11, end=13), lines) == {"path": "a.py", "line": 13, "side": "RIGHT",
                                                           "start_line": 11, "start_side": "RIGHT"}
    assert ghreview.anchor(L(start=12, end=42), lines)["start_line"] == 41  # one hunk: the last one hit
    assert ghreview.anchor(L(start=20, end=30), lines) is None              # outside the diff
    assert ghreview.anchor(L(start=11, side="old"), lines) == {"path": "a.py", "line": 11, "side": "LEFT"}
    fs = parse_findings([
        {"id": "1.f1", "severity": "major", "scope": "line", "title": "in diff", "body": "b",
         "locations": [{"path": "a.py", "start": 12, "end": 12}, {"path": "b.py", "start": 3, "role": "related"}]},
        {"id": "2.r1", "severity": "major", "scope": "line", "title": "outside", "body": "b", "rule": "x1",
         "locations": [{"path": "a.py", "start": 90}]},
        {"id": "1.f2", "severity": "nit", "scope": "pr", "title": "whole pr", "body": "b", "locations": []},
        {"id": "1.f3", "severity": "minor", "scope": "line", "title": "small in diff", "body": "b",
         "locations": [{"path": "a.py", "start": 11, "end": 11}]}])
    r = {"commit": "c" * 40, "reviewer": "p+v0001@medium-rc", "cost": 1.0, "parallel": 2, "rules_label": "o/r v0001"}
    out = ghreview.build(r, fs, DIFF, {"x1": {"when": "W"}}, "o/r")
    assert [c["line"] for c in out["comments"]] == [12] and out["event"] == "COMMENT" and out["commit_id"] == "c" * 40
    assert all(x.startswith(AI_MARK) for x in [out["body"]] + [c["body"] for c in out["comments"]])
    assert "outside" not in out["body"] and "whole pr" not in out["body"] and "**[major] in diff" not in out["body"]
    fc = out["file_comments"]  # a major off the diff's lines: a comment on its file, which the diff has
    assert [c["path"] for c in fc] == ["a.py", "a.py"] and "outside" in fc[0]["body"] and "**Where:**" in fc[0]["body"]
    assert "1 not on a changed line are comments on a file" in out["body"]
    assert "<sub>team rule `x1`</sub>" in fc[0]["body"]
    small = fc[1]["body"]  # the other minor/nit: one folded comment with its own thread, never inline
    assert "2 minor/nit findings</summary>" in small and "small in diff" in small and "whole pr" in small
    assert "<!-- lmreview: finding 1.f3 -->" in small and "<!-- lmreview: finding 1.f2 -->" in small
    assert "2 minor/nit findings are one folded comment" in out["body"]
    assert "`x1` applies when: W" in fc[0]["body"] and "o/r v0001" in out["body"]
    assert "<sub>general review</sub>" in out["comments"][0]["body"] and "found by" not in out["body"]
    assert "blob/" + "c" * 40 + "/b.py#L3" in out["comments"][0]["body"]
    c0 = out["comments"][0]["body"]
    assert c0.index("<details><summary>Other places</summary>") < c0.index("b.py#L3") and c0.rstrip().endswith("</details>")
    assert "<summary>Team rule</summary>" in fc[0]["body"]
    assert ghreview.build(r, fs, DIFF, {}, "o/r", inline=False)["comments"] == []


class FakeGH:
    """GitHub as post_payload and retract call it through `gh`: a pending review, threads added by
    GraphQL (one refused when its body holds "REFUSE"), the submit (refused for a body in `fail_submit`)."""

    def __init__(self, fail_submit: tuple = (), stale: list | None = None) -> None:
        self.calls, self.threads, self.fail_submit = [], [], fail_submit
        self.stale = stale  # pending reviews already on the PR: [(id, body, [comment bodies])]

    def __call__(self, cmd: list, **kw: object) -> subprocess.CompletedProcess:
        self.calls.append((cmd, kw.get("input")))
        ok = lambda out: subprocess.CompletedProcess(cmd, 0, json.dumps(out), "")  # noqa: E731
        if cmd[:3] == ["gh", "api", "graphql"]:
            v = json.loads(kw["input"])["variables"]["input"]
            if "REFUSE" in v["body"]:
                return ok({"errors": [{"message": "no"}]})
            if "NULL" in v["body"]:
                return ok({"data": {"addPullRequestReviewThread": {"thread": None}}})
            self.threads.append(v)
            return ok({"data": {"addPullRequestReviewThread": {"thread": {"id": "T"}}}})
        path = next(a for a in cmd if a.startswith("repos/"))
        if path.endswith("/reviews") and "POST" in cmd:
            if self.stale:
                return subprocess.CompletedProcess(cmd, 1, "", "422 one pending review")
            return ok({"id": 9, "node_id": "PRR"})
        if path.endswith("/reviews") and "--paginate" in cmd:
            return ok([{"id": i, "state": "PENDING", "body": b} for i, b, _ in self.stale or []])
        if "/reviews/" in path and path.endswith("/comments") and self.stale is not None and "--paginate" in cmd:
            rid = int(path.split("/")[-2])
            return ok([{"body": c} for i, _, cs in self.stale for c in cs if i == rid])
        if "DELETE" in cmd and self.stale:
            rid = int(path.split("/")[-1])
            self.stale = [x for x in self.stale if x[0] != rid]
            return ok({})
        if path.endswith("/events"):
            body = json.loads(kw["input"])["body"]
            if body in self.fail_submit:
                return subprocess.CompletedProcess(cmd, 1, "", "422")
            return ok({"id": 9, "html_url": "R", "body": body})
        if "--paginate" in cmd:
            return ok([{"id": 100 + i, "html_url": f"C{i}", "body": t["body"]} for i, t in enumerate(self.threads)])
        return ok({})


def test_post_review_falls_back() -> None:
    """When GitHub refuses the review, the flat one (every finding in the summary) is posted instead."""
    home, _ = new_home()
    out = home / "reviews" / "1-abc"
    out.parent.mkdir()
    for name, tag in ((".ghreview.json", "inline"), (".ghreview-flat.json", "flat")):
        pathlib.Path(str(out) + name).write_text(json.dumps({"commit_id": "c", "body": tag, "comments": [], "refs": {}}))
    gh = FakeGH(fail_submit=("inline",))
    real, ghreview.subprocess.run = ghreview.subprocess.run, gh
    try:
        assert ghreview.post_review("o/r", 1, out) == ("R", "")
    finally:
        ghreview.subprocess.run = real
    assert [c for c, _ in gh.calls if "DELETE" in c]  # the refused pending review is not left behind

def test_every_shown_finding_has_a_thread() -> None:
    """A PR-scope finding with a place on the diff is a line comment; one without a place is a comment on
    the most changed file; with no diff known (inline off) both are in the summary."""
    from lmreview.schema import parse_findings
    fs = parse_findings([
        {"id": "f1", "severity": "minor", "scope": "pr", "title": "docs", "body": "b", "rule": "x1",
         "locations": [{"path": "a.py", "start": 13}]},
        {"id": "f2", "severity": "major", "scope": "pr", "title": "split it", "body": "b", "locations": []}])
    r = {"commit": "c" * 40, "reviewer": "x", "cost": 0}
    out = ghreview.build(r, fs, DIFF, {}, "o/r")
    assert [(c["path"], c["line"]) for c in out["comments"]] == [("a.py", 13)]
    assert [c["path"] for c in out["file_comments"]] == ["a.py"] and "split it" in out["file_comments"][0]["body"]
    assert "split it" not in out["body"] and "docs" not in out["body"]
    flat = ghreview.build(r, fs, DIFF, {}, "o/r", inline=False)
    assert flat["comments"] == flat["file_comments"] == [] and "split it" in flat["body"] and "docs" in flat["body"]

def test_file_comments_posted_and_retracted() -> None:
    """One review: its threads, line and file ones, added in the payload's order, then submitted; a thread
    GitHub refuses is put in the summary. Retract deletes the review's comments (and file comments posted
    apart before 2026-11-30, by their mark)."""
    payload = {"commit_id": "c" * 40, "event": "COMMENT", "body": "S", "refs": {},
               "comments": [{"order": 1, "path": "a.py", "line": 12, "side": "RIGHT", "body": "minor on a line"}],
               "file_comments": [{"order": 0, "path": "a.py", "subject_type": "file", "body": "major on the file"},
                                 {"order": 2, "path": "b.py", "subject_type": "file", "body": "REFUSE list"}]}
    gh = FakeGH()
    real, ghreview.subprocess.run = ghreview.subprocess.run, gh
    try:
        review, why = ghreview.post_payload("o/r", 1, payload)
    finally:
        ghreview.subprocess.run = real
    assert [t["body"] for t in gh.threads] == ["major on the file", "minor on a line"]
    assert gh.threads[0]["subjectType"] == "FILE" and gh.threads[1]["line"] == 12 and gh.threads[0]["pullRequestReviewId"] == "PRR"
    assert "REFUSE list" in review["body"] and why == "1 threads GitHub refused are in the summary"
    assert json.loads(gh.calls[0][1]) == {"commit_id": "c" * 40}  # opened pending: nothing sent before the threads
    payload["file_comments"][1]["body"] = "NULL list"  # GitHub answering a null thread: also to the summary
    gh = FakeGH()
    real, ghreview.subprocess.run = ghreview.subprocess.run, gh
    try:
        review, why = ghreview.post_payload("o/r", 1, payload)
    finally:
        ghreview.subprocess.run = real
    assert "NULL list\n\n**Where:** `b.py`" in review["body"]


def test_stale_pending_review() -> None:
    """A pending review we left (no summary, only our comments) is deleted and the post goes through; a
    draft with the person's own words blocks the post and is kept."""
    from lmreview.history import AI_MARK
    payload = {"commit_id": "c", "body": "S", "refs": {}, "comments": [], "file_comments": []}
    for stale, posted in (([(4, "", [AI_MARK + " x"])], True), ([(4, "", ["my own note"])], False)):
        gh = FakeGH(stale=stale)
        real, ghreview.subprocess.run = ghreview.subprocess.run, gh
        try:
            review, why = ghreview.post_payload("o/r", 1, payload)
        finally:
            ghreview.subprocess.run = real
        assert bool(review) == posted and (gh.stale == [] if posted else gh.stale == stale), (stale, why)

    from lmreview.history import AI_MARK
    deleted = []

    def gh(cmd: list, **kw: object) -> subprocess.CompletedProcess:
        if "DELETE" in cmd:
            deleted.append(cmd[-1])
        elif cmd[-1].endswith("/reviews"):
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"id": 9, "node_id": "N", "body": AI_MARK}]), "")
        elif cmd[-1].endswith("/comments"):
            return subprocess.CompletedProcess(cmd, 0, json.dumps([
                {"id": 1, "pull_request_review_id": 9, "body": AI_MARK + " inline"},
                {"id": 2, "pull_request_review_id": 9, "body": AI_MARK + " on a file"},
                {"id": 3, "pull_request_review_id": 78, "body": AI_MARK + " other review"}]), "")
        return subprocess.CompletedProcess(cmd, 0, "{}", "")
    real, ghreview.subprocess.run = ghreview.subprocess.run, gh
    try:
        ghreview.retract("o/r", 1, 9)
    finally:
        ghreview.subprocess.run = real
    assert sorted(deleted) == ["repos/o/r/pulls/comments/1", "repos/o/r/pulls/comments/2"]

def test_refs_link_to_comments() -> None:
    """'root cause of f1' in a finding becomes the title of finding f1 of the same run, linked to its comment."""
    from lmreview.schema import parse_findings
    fs = parse_findings([
        {"id": "1.f1", "severity": "major", "scope": "line", "title": "First [one]", "body": "b",
         "locations": [{"path": "a.py", "start": 11}]},
        {"id": "1.f2", "severity": "major", "scope": "line", "title": "Second", "suggestion": "see f1",
         "body": "the root cause of f1; not `f1` in code, nor r1 or f9", "locations": [{"path": "a.py", "start": 12}]},
        {"id": "2.r1", "severity": "nit", "scope": "pr", "title": "Third", "body": "like f1", "locations": []}])
    p = ghreview.build({"commit": "c" * 40, "reviewer": "x", "cost": 0}, fs, DIFF, {}, "o/r")
    second = p["comments"][1]["body"]
    assert "the root cause of [[ref:1.f1]]; not `f1` in code, nor r1 or f9" in second and "see [[ref:1.f1]]" in second
    assert "like f1" in p["file_comments"][0]["body"]  # the rule check's own run has no f1
    gh = FakeGH()
    real, ghreview.subprocess.run = ghreview.subprocess.run, gh
    try:
        review, why = ghreview.post_payload("o/r", 1, p)
    finally:
        ghreview.subprocess.run = real
    sent = "".join(x or "" for _, x in gh.calls)
    assert "[[ref:" not in sent and "*First (one)*" in sent and '"refs"' not in sent
    calls = [c for c, _ in gh.calls]
    patches = [c for c in calls if "PATCH" in c]
    assert review["id"] == 9 and why == "" and len(patches) == 1 and patches[0][4].endswith("/comments/101")
    assert "the root cause of [First (one)](C0)" in patches[0][-1] and "see [First (one)](C0)" in patches[0][-1]
    assert not [c for c in calls if "PUT" in c]  # the summary mentions no other finding


def test_rule_sources() -> None:
    """A rule lists the comments it was learned from, from the dataset or the state's sources.json, mentions quieted."""
    home, _ = new_home()
    (home / "config.toml").write_text(watch.overlay("main", "2026-11-20"))
    ds = home / "data" / "dataset"
    ds.mkdir(parents=True)
    (ds / "comments.jsonl").write_text(json.dumps({"id": 1, "pr": 5, "author": "al", "body": "hi @bob, avoid this",
                                                   "url": "https://github.com/o/r/pull/5#discussion_r1"}) + "\n")
    (home / "state").mkdir()
    (home / "state" / "sources.json").write_text(json.dumps({"2": {"repo": "x/y", "pr": 9, "author": "cy", "url": "U", "quote": "q"}}))
    code = ("import sys, json; sys.path.insert(0, '.'); from lmreview.provenance import sources; "
            "print(json.dumps(sources({'evidence': [1, '2:0', 3, 1]})))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, **watch.env_for(home, "o/r")},
                         capture_output=True, text=True)
    got = json.loads(out.stdout or "null") if out.returncode == 0 else out.stderr
    assert [(s["repo"], s["pr"], s["author"]) for s in got] == [("o/r", 5, "al"), ("x/y", 9, "cy")], got
    assert got[0]["quote"] == "hi `@bob`, avoid this", got
    from lmreview.provenance import quiet
    assert quiet("see #12 and @al, not `@x #3` or a&#39;b; `cut") == "see `#12` and `@al`, not `@x #3` or a&#39;b; `cut`"


def test_book_links() -> None:
    """With a published book, the summary links the book and each cited rule links its section."""
    from lmreview.schema import parse_findings
    fs = parse_findings([{"id": "1.f1", "severity": "major", "scope": "line", "title": "T", "body": "b", "rule": "Ab-1",
                          "locations": [{"path": "a.py", "start": 11}]}])
    p = ghreview.build({"commit": "c" * 40, "reviewer": "x", "cost": 0, "rules_label": "o/r v0002"}, fs, DIFF,
                       {"Ab-1": {"when": "W"}}, "o/r", book_url="https://b/o__r/v0002.md")
    assert "[**o/r v0002**](https://b/o__r/v0002.md)" in p["body"]
    assert p["comments"][0]["body"].count("[`Ab-1`](https://b/o__r/v0002.md#ab-1)") == 2  # the label and the rule's text
    home, _ = new_home(book_repo="me/pub")
    assert watch.env_for(home, "o/r")["LMREVIEW_BOOK_URL"] == "https://github.com/me/pub/blob/rulebooks/o/r"
    home2, _ = new_home()
    assert "LMREVIEW_BOOK_URL" not in watch.env_for(home2, "o/r")


def test_public_book() -> None:
    home, _ = new_home()
    (home / "config.toml").write_text(watch.overlay("main", "2026-11-20"))
    seed = home / "seed.jsonl"
    seed.write_text(json.dumps({"id": "r-1", "when": "W", "expect": "E", "why": "Y", "evidence": [2], "tests": "secret"})
                    + "\n" + json.dumps({"id": "r-0", "when": "old", "status": "retired"}) + "\n")
    (home / "state").mkdir()
    (home / "state" / "sources.json").write_text(json.dumps({"2": {"repo": "x/y", "pr": 9, "author": "cy", "url": "U", "quote": "q"}}))
    code = ("import sys; sys.path.insert(0, '.'); from lmreview import state, provenance; state.init(sys.argv[1]); "
            "print(provenance.public_book('v0001', state.book_label('v0001')))")
    out = subprocess.run([sys.executable, "-c", code, str(seed)], cwd=ROOT, env={**os.environ, **watch.env_for(home, "o/r")},
                         capture_output=True, text=True)
    md = out.stdout
    assert "# Team review rules: o/r v0001" in md and "## r-1" in md and "**Expect** E" in md and "**Why** Y" in md, out.stderr
    assert '- [x/y#9](U) · cy: "q"' in md and "r-0" not in md and "secret" not in md


def test_env_and_repo_name() -> None:
    home, _ = new_home()
    env = watch.env_for(home, "o/r")
    assert env["LMREVIEW_STATE"] == str(home / "state") and env["LMREVIEW_GH_REPO"] == "o/r"
    for bad in ("o", "o/r/x", "o/r;rm", ""):
        try:
            watch.check_repo(bad)
        except ValueError:
            continue
        raise AssertionError(bad)


def test_history_skips_posted_reviews() -> None:
    from lmreview.history import AI_MARK, format_history
    ai = {"author": {"login": "bo"}, "createdAt": "2026-11-21T00:00:00Z", "body": AI_MARK + "\nAI", "path": "a.py"}
    raw = {"reviewThreads": {"nodes": [{"comments": {"nodes": [ai, {**ai, "body": "reply"}]}}]},
           "reviews": {"nodes": [{**ai, "submittedAt": ai["createdAt"], "state": "COMMENTED"}]},
           "comments": {"nodes": [{"author": {"login": "bo"}, "createdAt": "2026-11-21T00:00:00Z", "body": AI_MARK + "\nAI"},
                                  {"author": {"login": "al"}, "createdAt": "2026-11-22T00:00:00Z", "body": "human"}]}}
    h = format_history(raw)
    assert "human" in h and "AI" not in h and "reply" not in h, h


def test_pick_prs() -> None:
    """A one-off selection: by creation time, oldest/newest N, a date range, unreviewed heads unless again."""
    _, w = new_home(review_from="2026-11-30T00:00:00Z")  # the cycle's range does not apply to an explicit selection
    prs = [pr(n, str(n) * 40, created=f"2026-11-{10 + n:02d}T08:00:00Z", updated=f"2026-11-{29 - n:02d}T00:00:00Z")
           for n in range(1, 8)] + [pr(8, "8" * 40, draft=True, created="2026-11-01T00:00:00Z")]
    w["reviewed"] = {"2": {"commit": "2" * 40, "ok": True}}
    def nums(lo: str | None = None, hi: str | None = None, **kw: object) -> list[int]:
        return [p["number"] for p in watch.pick_prs(w, prs, lo=watch._bound(lo), hi=watch._bound(hi, end=True), **kw)]
    assert nums(oldest=3) == [1, 3, 4] and nums(newest=2) == [6, 7]
    assert nums("2026-11-13", "2026-11-15") == [3, 4, 5]  # the --to day included
    assert nums("2026-11-13", oldest=1) == [3] and nums(oldest=2, again=True) == [1, 2]
    assert nums(hi="2026-11-14T00:00:00Z") == [1, 3]
    assert watch._bound("2026-11-20T05:00:00-08:00") == "2026-11-20T13:00:00Z" == watch._bound("2026-11-20T13:00:00")


def test_reviews_run_at_once() -> None:
    """A cycle's reviews run in parallel; each is recorded and saved."""
    import threading
    import time
    home, w = new_home()
    calls: list = []
    inner = fake_lmreview(calls, write={"cost": 0.5, "findings": [{}]})
    live, most = [0], [0]
    gate = threading.Lock()

    def slow(*a: object) -> tuple:
        with gate:
            live[0] += 1
            most[0] = max(most[0], live[0])
        time.sleep(0.2)
        with gate:
            live[0] -= 1
        return inner(*a)
    watch.lmreview = slow
    lines = watch.review_many(home, w, [pr(n, str(n) * 40) for n in range(1, 5)], post=False)
    assert most[0] == 4 and [x.split()[0] for x in lines] == ["#1", "#2", "#3", "#4"], (most, lines)
    saved = watch.load(home)
    assert sorted(saved["reviewed"]) == ["1", "2", "3", "4"] and saved["spent"]["review"] == 2.0


ROLES = {"bob": "maintain", "ann": "admin", "carol": "write", "dave": "triage"}
watch.role = lambda repo, login: ROLES.get(login, "none")  # no GitHub


def comment(i: int, body: str, who: str = "bob", at: str = "2026-11-26T00:00:00Z") -> dict:
    return {"databaseId": i, "body": body, "createdAt": at, "authorAssociation": "COLLABORATOR", "author": {"login": who}}


def labeled(who: str) -> dict:
    """The ASK_LABEL on a PR, added by `who`."""
    return {"labels": {"nodes": [{"name": watch.ASK_LABEL}]},
            "timelineItems": {"nodes": [{"label": {"name": watch.ASK_LABEL}, "actor": {"login": who},
                                         "createdAt": "2026-11-26T00:00:00Z"}]}}


def test_asks() -> None:
    """A /lmreview command counts from a maintainer (admin / maintain, not an author with write access), once,
    and only since the repository was added; the label asks too when a maintainer added it; `deep` wins."""
    _, w = new_home()
    p = pr(1, "a" * 40) | {"comments": {"nodes": [
        comment(10, "/lmreview review please"), comment(11, "/lmreview review", who="carol"),
        comment(12, "/lmreview deep", at="2026-11-01T00:00:00Z"), comment(13, "see /lmreview review"),
        comment(14, "  /lmreview deep\nthanks")]}}
    assert watch.asks(w, p) == ("deep", [10, 14], False)
    w["reviewed"]["1"] = {"asks_done": [10, 14]}
    assert watch.asks(w, p) == (None, [], False)
    assert watch.asks(w, pr(2, "b" * 40) | labeled("ann")) == ("review", [], True)
    assert watch.asks(w, pr(2, "b" * 40) | labeled("dave")) == (None, [], False)  # triage can label: not enough
    assert watch.deep_of(w["settings"], {"asked": "deep"}) == 5


def test_cycle_asked_first_acked_and_statused() -> None:
    """An asked PR goes first, even handed over and already reviewed at this head; its asks are acknowledged
    on GitHub; every review sets the commit status, and a posted review is not posted twice."""
    home, w = new_home(post=True, max_reviews=1)
    w["reviewed"]["2"] = {"commit": "2" * 40, "ok": True, "file": str(home / "reviews" / "x"),
                          "handoff": {"decision": "ready"}, "at": "2026-11-26T00:00:00Z"}
    watch.save(home, w)
    prs = [pr(1, "1" * 40, created="2026-11-18T00:00:00Z"),
           pr(2, "2" * 40) | {"comments": {"nodes": [comment(20, "/lmreview review")]}}]
    api, statuses, posts = [], [], []
    real = (watch.open_prs, ghreview.api, ghreview.set_status, ghreview.post_review, watch.publish_book)
    watch.open_prs = lambda repo: prs
    ghreview.api = lambda m, path, body=None: api.append((m, path, body)) or subprocess.CompletedProcess([], 0, "", "")
    ghreview.set_status = lambda repo, sha, state, desc, url=None: statuses.append((sha[:1], state, desc)) or True
    ghreview.post_review = lambda repo, n, out, again=False: posts.append(n) or ("U", "")
    watch.publish_book = lambda home, w: None
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 0.1, "findings": [{"severity": "major"}]})
    try:
        out = watch.cycle(home)
        assert [c[1] for c in calls if c[0] == "review"] == ["2"] and "1 asked by people" in out, out
        assert api == [("POST", "repos/o/r/issues/comments/20/reactions", {"content": "eyes"}),
                       ("DELETE", "repos/o/r/issues/2/labels/lmreview-ready", None)], api  # a major: no longer ready
        assert statuses == [("2", "pending", "review in progress"), ("2", "success", "1 blocker/major open")], statuses
        w = watch.load(home)
        assert w["reviewed"]["2"]["asks_done"] == [20] and "handoff" not in w["reviewed"]["2"]
        assert watch.asks(w, prs[1])[0] is None and len(w["recent_cycles"]) == 1
        # the next cycle: #1 (auto), status "1 blocker/major open"
        statuses.clear()
        watch.cycle(home)
        assert statuses[-1] == ("1", "success", "1 blocker/major open"), statuses
        line = watch.backlog(watch.load(home), prs, now=NOW)
        assert line == "backlog: none", line
    finally:
        watch.open_prs, ghreview.api, ghreview.set_status, ghreview.post_review, watch.publish_book = real


def test_late_record() -> None:
    """A review that finished after the last record (the watcher stopped before recording it) is recorded
    without a new run."""
    home, w = new_home()
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 1.0, "findings": []})
    watch.review_one(home, w, pr(3, "3" * 40), post=False)
    assert w["reviewed"]["3"].get("pending") == "confirm"
    w["reviewed"]["3"]["at"] = "2026-01-01T00:00:00Z"
    (home / "reviews" / f"3-{'3' * 8}-2.json").write_text(json.dumps({"cost": 1.0, "findings": []}))
    n = len(calls)
    line = watch.review_one(home, w, pr(3, "3" * 40), post=False)
    assert len(calls) == n and "recorded late" in line and w["reviewed"]["3"]["file"].endswith("-2"), line


def test_post_review_once() -> None:
    """A review whose mark is already on the PR is not posted again; `again` posts it anyway."""
    home, _ = new_home()
    out = home / "reviews" / "1-abc"
    out.parent.mkdir(exist_ok=True)
    pathlib.Path(str(out) + ".ghreview.json").write_text(json.dumps(
        {"commit_id": "c", "body": "<!-- lmreview: AI review -->\nhi", "comments": [], "refs": {}}))
    mark = ghreview.POST_MARK.format("1-abc")
    gh = FakeGH(stale=[])
    real_paginate = gh.__call__

    def call(cmd: list, **kw: object) -> subprocess.CompletedProcess:
        if "--paginate" in cmd and cmd[-1].endswith("/reviews"):
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"body": "x " + mark, "html_url": "OLD"}]), "")
        return real_paginate(cmd, **kw)
    real, ghreview.subprocess.run = ghreview.subprocess.run, call
    try:
        assert ghreview.post_review("o/r", 1, out) == ("OLD", "already posted")
        url, _ = ghreview.post_review("o/r", 1, out, again=True)
        assert url == "R" and any(mark in (i or "") for _, i in gh.calls), gh.calls
    finally:
        ghreview.subprocess.run = real


def test_submit_error_but_submitted() -> None:
    """GitHub fails the submit call but submits the review anyway: it counts as posted; no flat review after it."""
    home, _ = new_home()
    out = home / "reviews" / "1-abc"
    out.parent.mkdir(exist_ok=True)
    for name, tag in ((".ghreview.json", "inline"), (".ghreview-flat.json", "flat")):
        pathlib.Path(str(out) + name).write_text(json.dumps({"commit_id": "c", "body": tag, "comments": [], "refs": {}}))
    gh = FakeGH(fail_submit=("inline",))

    def call(cmd: list, **kw: object) -> subprocess.CompletedProcess:
        if cmd[:3] == ["gh", "api", "repos/o/r/pulls/1/reviews/9"]:  # the review, read back after the error
            gh.calls.append((cmd, None))
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": 9, "state": "COMMENTED", "html_url": "R1"}), "")
        return gh(cmd, **kw)
    real, ghreview.subprocess.run = ghreview.subprocess.run, call
    try:
        assert ghreview.post_review("o/r", 1, out) == ("R1", "")
    finally:
        ghreview.subprocess.run = real
    assert not [c for c, _ in gh.calls if "DELETE" in c]
    assert sum(1 for c, i in gh.calls if c[-3:-2] and "/events" in " ".join(c)) == 1, gh.calls


def test_quiet() -> None:
    """A PR still being pushed to waits until it has had no new commit for quiet_minutes; an asked one does not."""
    _, w = new_home(quiet_minutes=30)
    head = lambda t: {"commits": {"nodes": [{"commit": {"committedDate": t}}]}}  # noqa: E731
    busy = pr(1, "1" * 40) | head("2026-11-27T11:50:00Z")          # 10 min before NOW
    calm = pr(2, "2" * 40) | head("2026-11-27T11:00:00Z")          # 60 min before NOW
    asked = pr(3, "3" * 40) | head("2026-11-27T11:55:00Z") | labeled("bob")
    a, auto, waiting = watch.due(w, [busy, calm, asked], NOW)
    assert ([p["number"] for p in a], [p["number"] for p in auto], [p["number"] for p in waiting]) == ([3], [2], [1])
    assert watch.backlog(w, [busy], NOW) == "backlog: none (1 waiting to be quiet)"
    assert watch.due(w, [busy], NOW + dt.timedelta(minutes=21))[1] != []


def test_asked_review_reopens_ready() -> None:
    """A maintainer's review of a PR handed over as ready that finds a blocker/major takes it back: label off,
    status says what is open, follow-ups resume. One that finds none keeps it ready."""
    for sev, ready in (("major", False), ("minor", True)):
        home, w = new_home()
        w["reviewed"]["7"] = {"commit": "7" * 40, "ok": True, "clean": 2, "rounds": 1, "file": str(home / "x"),
                              "at": "2026-11-26T00:00:00Z", "handoff": {"decision": "ready", "labeled": True}}
        api, statuses = [], []
        real = (ghreview.api, ghreview.set_status, ghreview.post_review, watch.publish_book)
        ghreview.api = lambda m, path, body=None, api=api: api.append((m, path)) or subprocess.CompletedProcess([], 0, "", "")
        ghreview.set_status = lambda repo, sha, state, desc, url=None, statuses=statuses: statuses.append(desc) or True
        ghreview.post_review = lambda repo, n, out, again=False: ("U", "")
        watch.publish_book = lambda home, w: None
        watch.lmreview = fake_lmreview([], write={"cost": 0.1, "findings": [{"severity": sev}]})
        try:
            line = watch.review_one(home, w, pr(7, "7" * 40) | {"asked": "review"}, post=True)
        finally:
            ghreview.api, ghreview.set_status, ghreview.post_review, watch.publish_book = real
        rec = w["reviewed"]["7"]
        if ready:
            assert rec["handoff"]["decision"] == "ready" and not api and "ready" in statuses[-1], (line, statuses)
        else:
            assert "handoff" not in rec and api == [("DELETE", "repos/o/r/issues/7/labels/lmreview-ready")], api
            assert statuses[-1] == "1 blocker/major open" and "back to the AI review loop" in line, (statuses, line)
            assert watch.to_review(w, [pr(7, "8" * 40)]) != []  # the next push is reviewed again


def test_ask_once_without_posting() -> None:
    """With posting off, an ask (comment or label) is still handled once: the next cycle does not review again."""
    home, w = new_home(post=False)
    prs = [pr(5, "5" * 40) | {"comments": {"nodes": [comment(50, "/lmreview review")]}},
           pr(6, "6" * 40) | labeled("bob")]
    w["reviewed"] = {"5": {"commit": "5" * 40, "ok": True, "at": "2026-11-26T00:00:00Z"},
                     "6": {"commit": "6" * 40, "ok": True, "at": "2026-11-26T00:00:00Z"}}
    watch.save(home, w)
    real = watch.open_prs
    watch.open_prs = lambda repo: prs
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 0.1, "findings": [{"severity": "major"}]})  # no confirm
    try:
        watch.cycle(home)
        watch.cycle(home)
    finally:
        watch.open_prs = real
    assert sorted(c[1] for c in calls if c[0] == "review") == ["5", "6"], calls  # once each, not every cycle


def test_late_record_first_review() -> None:
    """A first review that finished (and may be posted) but was not recorded is recorded, not run again."""
    home, w = new_home()
    (home / "reviews").mkdir(exist_ok=True)
    (home / "reviews" / f"4-{'4' * 8}.json").write_text(json.dumps({"cost": 1.0, "findings": []}))
    calls: list = []
    watch.lmreview = fake_lmreview(calls, write={"cost": 1.0, "findings": []})
    line = watch.review_one(home, w, pr(4, "4" * 40), post=False)
    assert not calls and "recorded late" in line and w["reviewed"]["4"]["ok"], line


def test_failed_run_not_recorded_late() -> None:
    """A run that wrote its .json and then failed is a failure: the retry runs again."""
    home, w = new_home()
    calls: list = []
    watch.lmreview = fake_lmreview(calls, code=1, write={"cost": 1.0, "findings": []})
    watch.review_one(home, w, pr(3, "3" * 40), post=False)
    assert w["reviewed"]["3"]["fails"] == 1
    watch.lmreview = fake_lmreview(calls, write={"cost": 1.0, "findings": []})
    line = watch.review_one(home, w, pr(3, "3" * 40), post=False)
    assert len(calls) == 2 and "recorded late" not in line and w["reviewed"]["3"]["ok"], line


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
            print("ok", name)
