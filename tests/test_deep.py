"""Deep review: several independent main reviews merged, each finding counting the reviews that raised it."""
import json
import pathlib
import tempfile

import lmreview.reviewer as rv
from lmreview import watch
from lmreview.state import prompt_id


def F(i: str, path: str, sev: str = "major", rule: str | None = None) -> dict:
    """A minimal finding on `path`."""
    return {"id": i, "severity": sev, "scope": "line", "title": i, "body": "b",
            "locations": [{"path": path, "start": 1, "end": 1, "side": "new", "role": "primary"}],
            **({"rule": rule} if rule else {})}


def fake_same_as(answers: list[list[dict]]) -> list:
    """Replace llm.run by a dedupe call that answers `answers` in turn; returns the prompts it got."""
    seen: list = []

    def run(prompt: str, effort: str, **kw: object) -> dict:
        seen.append(prompt)
        return {"text": f"```json\n{json.dumps(answers[len(seen) - 1])}\n```", "cost": 0.01}
    rv.llm.run = run
    return seen


def test_merge_counts_support() -> None:
    """A repeat adds to the kept finding's support; a new problem or another file's finding is kept."""
    old = rv.llm.run
    try:
        seen = fake_same_as([[{"item": 1, "same_as": 1}, {"item": 2, "same_as": None}],
                             [{"item": 1, "same_as": 1}]])
        merged, cost = rv.merge_reviews([[F("a", "x.py")],
                                         [F("a2", "x.py"), F("b", "x.py"), F("c", "y.py")],
                                         [F("a3", "x.py")]])
    finally:
        rv.llm.run = old
    assert [(f["id"], f["support"]) for f in merged] == [("a", 3), ("b", 1), ("c", 1)]
    assert len(seen) == 2 and "y.py" not in seen[0] and round(cost, 2) == 0.02  # other files never asked


def test_failed_dedupe_keeps_everything() -> None:
    """When the dedupe call fails, every finding of that review is kept (a repeat beats a loss)."""
    old = rv.llm.run

    def boom(*a: object, **kw: object) -> dict:
        raise RuntimeError("down")
    rv.llm.run = boom
    try:
        merged, _ = rv.merge_reviews([[F("a", "x.py")], [F("a2", "x.py")]])
    finally:
        rv.llm.run = old
    assert [(f["id"], f["support"]) for f in merged] == [("a", 1), ("a2", 1)]


def test_deep_run_reviewer() -> None:
    """N main reviews and one rule check: main findings merged with support, the result says "deep"."""
    pid = prompt_id()
    calls = {"main": 0, "dedupe": 0}

    def run(prompt: str, effort: str, **kw: object) -> dict:
        if kw.get("system"):  # rule check
            body: object = {"applies": [], "findings": []}
        elif prompt.startswith("Below, each numbered item"):
            calls["dedupe"] += 1
            body = [{"item": 1, "same_as": 1}]
        else:
            calls["main"] += 1
            body = [F(f"m{calls['main']}", "x.py")]
        return {"text": f"```json\n{json.dumps(body)}\n```", "cost": 0.1, "turns": 1, "denials": [], "usage": {},
                "model": "m"}
    old, old_rules = rv.llm.run, rv.load_rules
    rv.llm.run, rv.load_rules = run, lambda name: [{"id": "a1", "kind": "principle", "when": "w", "expect": "e"}]
    try:
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "PR.diff").write_text("diff --git a/x.py b/x.py\n")
            out = rv.run_reviewer(pathlib.Path(d), {"number": 1, "title": "t", "body": "b"},
                                  f"{pid}+v0043@medium-rc", deep=3)
    finally:
        rv.llm.run, rv.load_rules = old, old_rules
    assert calls == {"main": 3, "dedupe": 2}, calls
    assert out["deep"] == 3 and [f["support"] for f in out["findings"]] == [3]
    assert "found by 3/3 reviews" in rv.to_markdown({**out, "pr": 1, "title": "t", "commit": "c" * 40, "base": "d" * 40})


def test_watch_label_asks_for_a_deep_review() -> None:
    """A labeled PR gets the deep count; a head reviewed normally is reviewed again once labeled."""
    s = dict(watch.DEFAULTS)
    p = {"number": 7, "title": "t", "isDraft": False, "headRefOid": "a" * 40, "updatedAt": "2026-11-26T00:00:00Z",
         "baseRefName": "main", "author": {"login": "alice", "__typename": "User"}, "labels": {"nodes": []}}
    labeled = {**p, "labels": {"nodes": [{"name": "lmreview-deep"}]}}
    assert watch.deep_of(s, p) == 0 and watch.deep_of(s, labeled) == 5
    assert watch.deep_of({**s, "deep_label": None}, labeled) == 0
    w = {"settings": s, "reviewed": {"7": {"commit": "a" * 40, "ok": True}}}
    assert watch.to_review(w, [p]) == [] and watch.to_review(w, [labeled]) == [labeled]
    w["reviewed"]["7"]["deep"] = 5
    assert watch.to_review(w, [labeled]) == []


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
    print("ok")
