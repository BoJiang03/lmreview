"""Follow-up review (lmreview/followup.py, docs/followup-review.md) with stubs: no LLM, no GitHub."""
import json
import pathlib
import sys
import tempfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import lmreview.followup as fu  # noqa: E402
from lmreview import ghreview, watch  # noqa: E402
from lmreview import reviewer as rv  # noqa: E402


def F(i: str, path: str, start: int, sev: str = "major", title: str = "") -> dict:
    """A finding at `path`:`start`.

    Returns:
        the finding dict.
    """
    return {"id": i, "severity": sev, "scope": "line", "title": title or i, "body": "b",
            "locations": [{"path": path, "start": start, "end": start, "side": "new", "role": "primary"}]}


def reply(body: object) -> dict:
    """An llm.run result whose text is `body` as a JSON block.

    Returns:
        the result dict.
    """
    return {"text": f"```json\n{json.dumps(body)}\n```", "cost": 0.01, "turns": 1, "denials": [], "usage": {}}


DIFF = """diff --git a/x.py b/x.py
--- a/x.py
+++ b/x.py
@@ -10,0 +11,3 @@ def f():
+a
+b
+c
@@ -40 +43,0 @@ def g():
-gone
"""


def test_tracked_of_an_old_record() -> None:
    """A record made before follow-ups: its findings, all open, keyed by commit and id."""
    t = fu.tracked_of({"commit": "a" * 40, "findings": [F("1.f1", "x.py", 1)]})
    assert [(x["key"], x["status"]) for x in t] == [("aaaaaaaa:1.f1", "open")]


def run_follow(track_answer: dict, groups: list) -> dict:
    """follow_up on a fake earlier review of head a…a (three findings, one already fixed) and a new review
    of head b…b, with the tracking call answering `track_answer` and the grouping call `groups`.

    Returns:
        the follow-up review.
    """
    prior = {"commit": "a" * 40, "tracked": [
        {"key": "aaaaaaaa:1.f1", "finding": F("1.f1", "x.py", 5, title="old bug"), "commit": "a" * 40,
         "status": "open", "note": ""},
        {"key": "aaaaaaaa:1.f2", "finding": F("1.f2", "x.py", 6, "minor", "naming"), "commit": "a" * 40,
         "status": "open", "note": ""},
        {"key": "aaaaaaaa:1.f3", "finding": F("1.f3", "x.py", 7, title="done"), "commit": "a" * 40,
         "status": "fixed", "note": "earlier"}]}
    new = [F("1.f1", "x.py", 12, title="same as old bug"), F("1.f2", "x.py", 30, "nit", "old line nit"),
           F("1.f3", "x.py", 12, "minor", "new line minor"), F("1.f4", "x.py", 30, "major", "old line major")]

    def run(prompt: str, effort: str, **kw: object) -> dict:
        if prompt.startswith("You are following up"):
            assert "aaaaaaaa:1.f3" not in prompt and "reply by alice: it is fine" in prompt
            return reply({"items": [{"key": k, **v} for k, v in track_answer.items()]})
        assert prompt.startswith("Below are the findings of")
        return reply({"groups": groups})
    old = (rv.llm.run, fu.llm.run, fu.ai_threads, fu.since_diff)
    rv.llm.run = fu.llm.run = run
    fu.ai_threads = lambda repo, pr: {"aaaaaaaa:1.f2": {"thread": "T2", "resolved": False, "replies": [
        {"who": "alice", "at": "t", "body": "it is fine"}]}}
    fu.since_diff = lambda repo, a, b: DIFF
    try:
        with tempfile.TemporaryDirectory() as d:
            return fu.follow_up(pathlib.Path(d), {"number": 7, "title": "t"},
                                {"commit": "b" * 40, "findings": new, "cost": 1.0, "usage": {}}, prior,
                                pathlib.Path(d), "o/r", "medium")
    finally:
        rv.llm.run, fu.llm.run, fu.ai_threads, fu.since_diff = old


def test_follow_up() -> None:
    """Tracked statuses, a repeat dropped, the other new findings kept as one set wherever they are."""
    out = run_follow({"aaaaaaaa:1.f1": {"status": "open", "note": "still at x.py:12"},
                      "aaaaaaaa:1.f2": {"status": "withdrawn", "note": "the author's naming is the project's"}},
                     [["1.aaaaaaaa:1.f1", "2.1.f1"], ["1.aaaaaaaa:1.f2"], ["2.1.f2"], ["2.1.f3"], ["2.1.f4"]])
    assert [f["title"] for f in out["findings"]] == ["old line nit", "new line minor", "old line major"]
    assert "folded" not in out
    fu_ = out["followup"]
    assert fu_["counts"] == {"open": 1, "fixed": 1, "disputed": 0, "withdrawn": 1} and fu_["repeats"] == 1
    assert out["cost"] == 1.02
    assert [t["key"] for t in out["tracked"]][3:] == ["bbbbbbbb:1.f2", "bbbbbbbb:1.f3", "bbbbbbbb:1.f4"]
    ups = fu.thread_updates(out)
    assert len(ups) == 1 and ups[0]["thread"] == "T2" and ups[0]["resolve"] and "Withdrawn" in ups[0]["body"]
    lines = fu.progress_lines(out)
    assert "1 open, 1 fixed, 1 withdrawn" in lines[0] and "repeated earlier" in "\n".join(lines)
    j = "\n".join(lines)  # settled ones folded, the open one in view
    assert j.index("**open**") < j.index("<details><summary>1 fixed, 1 withdrawn</summary>") < j.index("**fixed**")


def test_failed_calls_keep_everything() -> None:
    """A tracking answer missing a key leaves its status; a failed grouping keeps every new finding."""
    out = run_follow({}, [])
    assert all(t["status"] == "open" for t in out["followup"]["items"] if t["key"] != "aaaaaaaa:1.f3")
    assert len(out["findings"]) == 4 and fu.thread_updates(out) == []


def test_pages_show_progress() -> None:
    """The review page and the GitHub review body open with the progress; an old record's folded findings
    are shown with the others."""
    out = run_follow({"aaaaaaaa:1.f1": {"status": "fixed", "note": "n"}}, [])
    r = {**out, "pr": 7, "title": "t", "base": "c" * 40, "reviewer": "", "repo": "o/r"}
    md = rv.to_markdown(r)
    assert "Follow-up of the AI review" in md and "unchanged since" not in md
    body = ghreview.build(r, rv.load_findings(r), "", {}, "o/r")["body"]
    assert "Follow-up of the AI review" in body and "new findings" in body and "unchanged since" not in body
    old = {**r, "folded": [F("9", "x.py", 30, "nit", "set apart once")]}
    assert "set apart once" in rv.to_markdown(old) and "set apart once" in ghreview.build(old, rv.load_findings(old), "", {}, "o/r")["body"]


def test_watch_follows_the_last_good_head() -> None:
    """watch passes the last good review of another head; a failed try keeps pointing at it."""
    with tempfile.TemporaryDirectory() as d:
        home = pathlib.Path(d)
        (home / "reviews").mkdir()
        (home / "reviews" / "7-aaaaaaaa.json").write_text("{}")
        w = {"reviewed": {"7": {"commit": "a" * 40, "ok": True}}, "settings": dict(watch.DEFAULTS),
             "spent": {"review": 0.0}}
        assert watch.prior_record(home, w, 7, "b" * 40) == home / "reviews" / "7-aaaaaaaa.json"
        assert watch.prior_record(home, w, 7, "a" * 40) == home / "reviews" / "7-aaaaaaaa.json"  # a confirmation
        old = watch.save
        watch.save = lambda h, x: None
        try:
            watch._record(home, w, {"number": 7, "headRefOid": "b" * 40}, False, home / "reviews" / "7-bbbbbbbb",
                          1, "boom", 0)
        finally:
            watch.save = old
        assert w["reviewed"]["7"]["last_ok_file"] == str(home / "reviews" / "7-aaaaaaaa")
        assert watch.prior_record(home, w, 7, "b" * 40) == home / "reviews" / "7-aaaaaaaa.json"


def rec_with(new: list[str], items: list[tuple[str, str]] = ()) -> dict:
    """A review record with new findings of severities `new` and tracked (severity, status) items.

    Returns:
        the record.
    """
    return {"commit": "c" * 40, "findings": [F(f"f{i}", "x.py", 1, sv) for i, sv in enumerate(new)],
            "followup": {"items": [{"severity": sv, "status": st, "title": "t", "commit": "a" * 40}
                                   for sv, st in items]} if items else None}


def test_decide() -> None:
    """Two clean reviews in a row: ready; a disputed major: at once; still major at the cap: limit."""
    from lmreview import handoff
    d = handoff.decide
    assert d(rec_with(["minor"]), {}, False, 5) == {"rounds": 1, "clean": 1, "decision": "confirm"}
    assert d(rec_with([]), {"rounds": 1, "clean": 1}, True, 5) == {"rounds": 1, "clean": 2, "decision": "ready"}
    assert d(rec_with(["major"]), {"rounds": 1, "clean": 1}, True, 5)["decision"] is None
    assert d(rec_with([], [("major", "open")]), {"rounds": 2}, False, 5) == {"rounds": 3, "clean": 0, "decision": None}
    assert d(rec_with([], [("major", "disputed")]), {}, False, 5)["decision"] == "disputed"
    assert d(rec_with(["blocker"]), {"rounds": 4}, False, 5)["decision"] == "limit"
    assert d(rec_with(["blocker"]), {"rounds": 9}, False, 0)["decision"] is None


def test_watch_rounds_confirm_and_handoff() -> None:
    """watch: a clean review asks for a confirmation of the same head; the second clean one hands the PR to
    people (not posted: recorded only) and it is not reviewed again; a rebase is not reviewed."""
    with tempfile.TemporaryDirectory() as d:
        home = pathlib.Path(d)
        (home / "reviews").mkdir()
        w = {"repo": "o/r", "reviewed": {}, "settings": dict(watch.DEFAULTS), "spent": {"review": 0.0}}
        pr = {"number": 7, "headRefOid": "a" * 40, "isDraft": False, "author": {"login": "x"},
              "createdAt": "2026-11-01T00:00:00Z", "labels": {"nodes": []}}
        seen = []

        def fake(home_: pathlib.Path, repo: str, args: list, log: str) -> tuple:
            seen.append(args)
            out = pathlib.Path(args[args.index("--out") + 1])
            out.with_suffix(".json").write_text(json.dumps({"commit": pr["headRefOid"], "cost": 0.1, "findings": []}))
            return 0, ""
        old = (watch.lmreview, watch.save, watch.patch_id)
        watch.lmreview, watch.save, watch.patch_id = fake, (lambda h, x: None), (lambda h, r, n, c=None: "P1")
        try:
            assert "confirm" in watch.review_one(home, w, pr, post=False)
            assert w["reviewed"]["7"]["pending"] == "confirm" and watch.to_review(w, [pr]) == [pr]
            line = watch.review_one(home, w, pr, post=False)
            assert "--prior" in seen[-1] and seen[-1][seen[-1].index("--out") + 1].endswith("7-aaaaaaaa-2"), seen[-1]
            assert "handed to people (ready)" in line and w["reviewed"]["7"]["rounds"] == 1, line
            assert watch.to_review(w, [pr]) == [] and watch.to_review(w, [{**pr, "headRefOid": "b" * 40}]) == []
            w["reviewed"]["7"].pop("handoff")
            assert "a rebase" in watch.review_one(home, w, {**pr, "headRefOid": "b" * 40}, post=False)
            assert len(seen) == 2 and w["reviewed"]["7"]["commit"] == "b" * 40
        finally:
            watch.lmreview, watch.save, watch.patch_id = old


def test_watch_failures_and_relabel() -> None:
    """A failed confirmation is not a round; a failed deep review is tried again; a review that raises is
    one FAILED line; a handoff not labeled is labeled by the next posting cycle."""
    with tempfile.TemporaryDirectory() as d:
        home = pathlib.Path(d)
        (home / "reviews").mkdir()
        w = {"repo": "o/r", "settings": dict(watch.DEFAULTS), "spent": {"review": 0.0},
             "reviewed": {"7": {"commit": "a" * 40, "ok": True, "rounds": 1, "clean": 1, "pending": "confirm",
                                "file": str(home / "reviews" / "7-aaaaaaaa")}}}
        pr = {"number": 7, "headRefOid": "a" * 40}
        from lmreview import handoff as hf
        old = (watch.save, hf.post)
        watch.save = lambda h, x: None
        try:
            watch._record(home, w, pr, False, home / "reviews" / "7-aaaaaaaa-2", 1, "boom", 0)
            r = w["reviewed"]["7"]
            assert r["last_ok_commit"] == "a" * 40 and r["pending"] == "confirm" and "deep" not in r
            assert watch.to_review(w, [{**pr, "isDraft": False, "author": {"login": "x"},
                                        "createdAt": "2026-11-01T00:00:00Z", "labels": {"nodes": []}}])
            w["reviewed"]["8"] = {"handoff": {"decision": "ready", "labeled": False}}
            hf.post = lambda repo, n, dec: "label lmreview-ready"
            assert watch.relabel(w) == ["#8: handoff ready: label lmreview-ready"] and watch.relabel(w) == []

            def boom(*a: object) -> str:
                raise RuntimeError("x")
            old_one, watch.review_one = watch.review_one, boom
            try:
                assert "FAILED: RuntimeError" in watch._guarded(home, w, pr, False, True)
            finally:
                watch.review_one = old_one
        finally:
            watch.save, hf.post = old

def test_drop_repeats_keeps_the_higher_severity() -> None:
    """A rule-check repeat of a main finding on the same file is dropped and lends its higher severity."""
    main = [F("f1", "x.py", 1, "minor", "a"), F("f2", "x.py", 9, "nit", "b"), F("f3", "y.py", 1, "nit", "c")]
    rc = [F("r1", "x.py", 3, "major", "a again"), F("r2", "x.py", 4, "minor", "new"), F("r3", "z.py", 1, "major")]
    old = rv.llm.run
    rv.llm.run = lambda prompt, effort, **kw: reply([{"pair": 1, "same": True, "a": 1}, {"pair": 2, "same": False}])
    try:
        kept, _ = rv.drop_repeats(main, rc)
    finally:
        rv.llm.run = old
    assert [f["id"] for f in kept] == ["r2", "r3"] and [f["severity"] for f in main] == ["major", "nit", "nit"]
    main = [F("f1", "x.py", 1, "nit"), F("f2", "x.py", 9, "nit")]
    for a, want in (("A2", ["nit", "major"]), ("?", ["nit", "nit"])):  # "A2" is read; unreadable: nothing rated up
        rv.llm.run = lambda prompt, effort, a=a, **kw: reply([{"pair": 1, "same": True, "a": a}])
        try:
            m = [dict(f) for f in main]
            rv.drop_repeats(m, [F("r1", "x.py", 3, "major")])
        finally:
            rv.llm.run = old
        assert [f["severity"] for f in m] == want, (a, m)

def test_shared_thread_of_the_folded_list() -> None:
    """Every finding of the folded list maps to its one thread (replies seen by tracking), and a status
    change there gets no per-finding reply."""
    from lmreview.history import AI_MARK
    body = AI_MARK + "\n<!-- lmreview: finding f2 -->\n<!-- lmreview: finding f3 -->\nlist"
    page = {"repository": {"pullRequest": {"reviewThreads": {"pageInfo": {"hasNextPage": False}, "nodes": [
        {"id": "T", "isResolved": False, "comments": {"nodes": [
            {"body": body, "originalCommit": {"oid": "a" * 40}},
            {"body": "f2 is fine as is", "author": {"login": "alice"}, "createdAt": "t"}]}}]}}}}
    old = fu.github.gh_graphql
    fu.github.gh_graphql = lambda *a, **k: page
    try:
        th = fu.ai_threads("o/r", 7)
    finally:
        fu.github.gh_graphql = old
    assert set(th) == {"aaaaaaaa:f2", "aaaaaaaa:f3"} and th["aaaaaaaa:f2"]["shared"]
    assert th["aaaaaaaa:f3"]["replies"][0]["body"] == "f2 is fine as is"
    r = {"commit": "b" * 40, "followup": {"items": [
        {"key": "aaaaaaaa:f2", "status": "withdrawn", "prev": "open", "thread": "T", "shared": True, "note": "n"},
        {"key": "aaaaaaaa:f1", "status": "fixed", "prev": "open", "thread": "U", "note": ""}]}}
    assert [u["thread"] for u in fu.thread_updates(r)] == ["U"]

if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
            print("ok", name)
