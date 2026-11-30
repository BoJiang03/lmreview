"""Deep review: independent main reviews merged by a grouping call, run until one adds no new major+."""
import json
import pathlib
import tempfile

import lmreview.reviewer as rv
from lmreview import watch
from lmreview.state import prompt_id


def F(i: str, path: str, sev: str = "major", body: str = "b") -> dict:
    """A minimal finding on `path`.

    Returns:
        the finding dict.
    """
    return {"id": i, "severity": sev, "scope": "line", "title": i, "body": body,
            "locations": [{"path": path, "start": 1, "end": 1, "side": "new", "role": "primary"}]}


def reply(body: object) -> dict:
    """An llm.run result whose text is `body` as a JSON block.

    Returns:
        the result dict.
    """
    return {"text": f"```json\n{json.dumps(body)}\n```", "cost": 0.01, "turns": 1, "denials": [], "usage": {},
            "model": "m"}


def test_grouping_merges_across_files() -> None:
    """Groups may span files; the kept finding is the most severe; support counts reviews, not findings."""
    old = rv.llm.run
    rv.llm.run = lambda *a, **kw: reply({"groups": [["1.a", "2.a2", "2.c"], ["2.b"]]})
    try:
        merged, cost, err = rv.merge_reviews([[F("a", "x.py", "minor")], [F("a2", "y.py"), F("b", "x.py"), F("c", "z.py")]])
    finally:
        rv.llm.run = old
    assert [(f["id"], f["severity"], f["support"], f["sources"]) for f in merged] == [
        ("a2", "major", 2, ["1.a", "2.a2", "2.c"]), ("b", "major", 1, ["2.b"])]
    assert cost == 0.01 and err is None


def test_failed_or_partial_grouping_keeps_everything() -> None:
    """A failed call merges nothing; ids the call leaves out or invents are handled."""
    old = rv.llm.run

    def boom(*a: object, **kw: object) -> dict:
        raise RuntimeError("down")
    try:
        rv.llm.run = boom
        merged, _, err = rv.merge_reviews([[F("a", "x.py")], [F("a2", "x.py")]])
        assert [f["support"] for f in merged] == [1, 1] and err == "down"
        rv.llm.run = lambda *a, **kw: reply({"groups": [["1.a", "9.zz"]]})
        merged, _, _ = rv.merge_reviews([[F("a", "x.py")], [F("a2", "x.py")]])
        assert [f["sources"] for f in merged] == [["1.a"], ["2.a2"]]
    finally:
        rv.llm.run = old


def run_deep(groups_of: object, most: int, drop: object = None) -> tuple[dict, dict]:
    """run_reviewer with a fake model: review k finds "m" (shared) and "u<k>" (its own, major); the grouping
    call answers groups_of(ids).

    Returns:
        (the review, call counts).
    """
    calls = {"main": 0, "group": 0}

    def run(prompt: str, effort: str, **kw: object) -> dict:
        if kw.get("system"):
            return reply({"applies": [{"rule": "a1", "violated": True, "why": "w"}], "findings": [
                {**F("r1", "x.py", "minor"), "rule": "a1"}]})
        if prompt.startswith("Below are pairs"):  # drop_repeats: the rule check's finding is a different problem
            return reply([])
        if prompt.startswith("Below are the findings of"):
            calls["group"] += 1
            ids = [line[1:line.index("]")] for line in prompt.splitlines() if line.startswith("[")]
            return reply({"groups": groups_of(ids)})
        calls["main"] += 1
        return reply([F("m", "x.py"), F(f"u{calls['main']}", "y.py")])
    old, old_rules, old_drop = rv.llm.run, rv.load_rules, rv.drop_repeats
    rv.llm.run, rv.load_rules = run, lambda name: [{"id": "a1", "kind": "principle", "when": "w", "expect": "e"}]
    if drop:
        rv.drop_repeats = drop
    try:
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "PR.diff").write_text("diff --git a/x.py b/x.py\n")
            out = rv.run_reviewer(pathlib.Path(d), {"number": 1, "title": "t", "body": "b"},
                                  f"{prompt_id()}+v0043@medium-rc", deep=most)
    finally:
        rv.llm.run, rv.load_rules, rv.drop_repeats = old, old_rules, old_drop
    return out, calls


def test_deep_stops_when_a_review_adds_no_major() -> None:
    """Every review's own finding is the same problem: the second review adds nothing new, so two run."""
    out, calls = run_deep(lambda ids: [[i for i in ids if ".m" in i], [i for i in ids if ".u" in i]], 5)
    assert calls == {"main": 2, "group": 1} and out["deep"] == 2 and out["deep_max"] == 5
    assert sorted(f["support"] for f in out["findings"] if not f["id"].startswith("rc.")) == [2, 2]
    md = rv.to_markdown({**out, "pr": 1, "title": "t", "commit": "c" * 40, "base": "d" * 40})
    assert "found by 2/2 reviews" in md and "up to 5" in md


def test_deep_goes_on_while_reviews_add_majors() -> None:
    """Every review adds a problem of its own: it runs to the cap."""
    out, calls = run_deep(lambda ids: [[i for i in ids if ".m" in i]] + [[i] for i in ids if ".u" in i], 4)
    assert calls["main"] == 4 and out["deep"] == 4
    assert sorted(f["support"] for f in out["findings"] if not f["id"].startswith("rc.")) == [1, 1, 1, 1, 4]


def test_failed_merge_stops_and_says_so() -> None:
    """A grouping call that fails: nothing merged, no more reviews, the error is kept."""
    def groups_of(ids: list) -> object:
        raise RuntimeError("no groups")
    out, calls = run_deep(groups_of, 5)
    assert calls["main"] == 2 and out["merged"] is False and out["merge_error"] == "no groups"


def test_failed_rule_dedupe_keeps_the_review() -> None:
    """The rule check's dedupe call failing keeps its findings instead of losing the paid reviews."""
    def boom(main: list, rc: list, confirm: bool = True) -> tuple:
        raise RuntimeError("timeout")
    out, _ = run_deep(lambda ids: [[i for i in ids if ".m" in i], [i for i in ids if ".u" in i]], 5, boom)
    assert any(f["id"].startswith("rc.") for f in out["findings"])


def test_watch_label_asks_for_a_deep_review() -> None:
    """A labeled PR gets the deep count; a head reviewed normally is reviewed again once labeled."""
    s = dict(watch.DEFAULTS)
    p = {"number": 7, "title": "t", "isDraft": False, "headRefOid": "a" * 40, "updatedAt": "2026-11-26T00:00:00Z",
         "createdAt": "2026-11-25T00:00:00Z",
         "baseRefName": "main", "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}}
    labeled = {**p, "labels": {"nodes": [{"name": "lmreview-deep"}]}}
    assert watch.deep_of(s, p) == 0 and watch.deep_of(s, labeled) == 5
    assert watch.deep_of({**s, "deep_label": None}, labeled) == 0
    assert watch.deep_of({**s, "deep": 1}, labeled) == 0  # one review is a normal review
    w = {"settings": s, "reviewed": {"7": {"commit": "a" * 40, "ok": True}}}
    assert watch.to_review(w, [p]) == [] and watch.to_review(w, [labeled]) == [labeled]
    w["reviewed"]["7"]["deep"] = 5
    assert watch.to_review(w, [labeled]) == []


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
    print("ok")
