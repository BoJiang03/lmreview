"""The rule check reads the whole book from a fixed system prompt and lists only the rules that apply."""
import json
import pathlib
import tempfile

import lmreview.reviewer as rv
from lmreview.state import prompt_id

RULES = [{"id": "a1", "kind": "principle", "when": "w1", "expect": "e1"},
         {"id": "b2", "kind": "knowledge", "when": "w2", "expect": "e2", "paths": ["docs/*"]},
         {"id": "c3", "kind": "principle", "when": "w3", "expect": "e3", "status": "retired"}]


def F(i: str, sev: str, rule: str | None = None) -> dict:
    """A minimal finding."""
    return {"id": i, "severity": sev, "scope": "pr", "title": i, "body": "b", "locations": [],
            **({"rule": rule} if rule else {})}


def test_book_system_is_the_same_for_every_pr() -> None:
    """The system prompt holds every active rule (path-scoped too), never a retired one, and nothing of the PR."""
    s = rv.book_system(RULES, False)
    assert "[a1]" in s and "[b2]" in s and "[c3]" not in s  # path-scoped rules too; retired ones never
    assert s == rv.book_system(list(RULES), False)


def test_applies_list_becomes_a_verdict_per_checked_rule() -> None:
    """Rules listed in "applies" apply; the other checked rules get a not-applicable verdict."""
    text = '```json\n{"applies": [{"rule": "a1", "violated": true, "why": "x"}], "findings": []}\n```'
    out = rv._parsed({"text": text, "cost": 0, "turns": 1, "denials": []}, rulecheck=True, checked=["a1", "b2"])
    assert out["verdicts"] == [{"rule": "a1", "applies": True, "violated": True, "why": "x"},
                               {"rule": "b2", "applies": False, "violated": False, "why": "not listed as applying"}]
    assert [f["rule"] for f in out["findings"]] == ["a1"]  # a violation without a finding still reaches the review


def test_only_the_checked_rules_are_kept() -> None:
    """vet checks some rules but the model sees the whole book: verdicts and findings on others are dropped."""
    text = ('```json\n{"applies": [{"rule": "a1", "violated": false}, {"rule": "b2", "violated": true}, '
            '{"rule": "a1", "violated": false}], "findings": [' + json.dumps(F("r1", "minor", "b2")) + "]}\n```")
    out = rv._parsed({"text": text, "cost": 0, "turns": 1, "denials": []}, rulecheck=True, checked=["a1"])
    assert [v["rule"] for v in out["verdicts"]] == ["a1"] and out["findings"] == []


def test_old_rulecheck_prompt_still_parses() -> None:
    """A watch home rendered before the change asks for a verdict per rule; that output still parses."""
    text = '```json\n{"verdicts": [{"rule": "a1", "applies": true, "violated": false, "why": "x"}], "findings": []}\n```'
    out = rv._parsed({"text": text, "cost": 0, "turns": 1, "denials": []}, rulecheck=True, checked=["a1"])
    assert out["verdicts"] == [{"rule": "a1", "applies": True, "violated": False, "why": "x"}]
    old = '{shared}\n#{number} {title} {body}\n{rules}'  # an old template's placeholders all get a value
    assert old.format(shared="", rules="r", rule_ids="", context="", number=1, title="t", body="b")


def test_rule_check_reads_the_book_from_its_system_prompt() -> None:
    """The rule check gets the book as its system prompt and the rule ids in its message; both sides' findings stay."""
    pid = prompt_id()
    calls: list = []

    def run(prompt: str, effort: str, **kw: object) -> dict:
        calls.append(kw.get("system"))
        if kw.get("system"):  # the rule check: the book is its system prompt, the PR is in the message
            assert kw["system"].startswith(rv.BOOK_HEAD) and "Rules to check" in prompt and "a1" in prompt
            body = {"applies": [{"rule": "a1", "violated": True, "why": "x"}], "findings": [F("r1", "nit", "a1")]}
        else:
            body = [F("f1", "major"), F("f2", "nit")]
        return {"text": f"```json\n{json.dumps(body)}\n```", "cost": 0.1, "turns": 1, "denials": [], "usage": {},
                "model": "m"}
    old, old_rules, old_drop = rv.llm.run, rv.load_rules, rv.drop_repeats
    rv.llm.run, rv.load_rules = run, lambda name: RULES
    rv.drop_repeats = lambda main, rc, confirm=True: (list(rc), 0.0)
    try:
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "PR.diff").write_text("diff --git a/x.py b/x.py\n")
            out = rv.run_reviewer(pathlib.Path(d), {"number": 1, "title": "t", "body": "b"}, f"{pid}+v0043@medium-rc")
    finally:
        rv.llm.run, rv.load_rules, rv.drop_repeats = old, old_rules, old_drop
    sev = sorted((f.get("rule") is not None, f["severity"]) for f in out["findings"])
    assert sev == [(False, "major"), (False, "nit"), (True, "nit")], sev


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
    print("ok")
