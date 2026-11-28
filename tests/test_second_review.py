import json
import pathlib
import tempfile

import lmreview.reviewer as rv
from lmreview.state import prompt_id

F = lambda i, path, title: {"id": i, "severity": "major", "scope": "line", "title": title, "body": "b",  # noqa: E731
                            "locations": [{"path": path, "start": 1, "end": 2, "side": "new", "role": "primary"}]}


def fake_llm(risk: int, calls: list):
    def run(prompt, effort, **kw):
        calls.append(prompt)
        if prompt.startswith("Below are pairs"):  # dedupe: the first pair repeats
            text = '```json\n[{"pair": 1, "same": true}]\n```'
        else:
            n = sum(1 for c in calls if not c.startswith("Below are pairs"))
            fs = [F("f1", "a.py", "same problem")] + ([F("f2", "b.py", f"new problem {n}")] if n > 1 else [])
            text = f"RISK: {risk}\n```json\n{json.dumps(fs)}\n```"
        return {"text": text, "cost": 0.1, "turns": 1, "denials": [], "usage": {}, "model": "m"}
    return run


def review(risk: int) -> tuple[dict, list]:
    calls: list = []
    old = rv.llm.run
    rv.llm.run = fake_llm(risk, calls)
    try:
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "PR.diff").write_text("")
            out = rv.run_reviewer(pathlib.Path(d), {"number": 1, "title": "t", "body": "b"}, f"{prompt_id()}@medium")
    finally:
        rv.llm.run = old
    return out, calls


def test_self_risk():
    assert rv.self_risk("RISK: 55\n```json\n[]\n```") == 55
    assert rv.self_risk("```json\n[]\n```") is None


def test_low_risk_one_review():
    out, calls = review(20)
    assert len(calls) == 1 and out["risk"] == 20 and "second" not in out
    assert [f["id"] for f in out["findings"]] == ["f1"]


def test_high_risk_second_review_adds_only_new_findings():
    out, calls = review(80)
    assert len(calls) == 3  # two reviews + one dedupe call
    assert [f["title"] for f in out["findings"]] == ["same problem", "new problem 2"]
    assert out["second"]["kept"] == 1 and abs(out["cost"] - 0.3) < 1e-9


def test_new_findings_keeps_other_files_without_a_call():
    kept, cost = rv.new_findings([F("f1", "a.py", "x")], [F("g1", "c.py", "y")])
    assert [f["id"] for f in kept] == ["g1"] and cost == 0.0


def test_second_review_failure_keeps_the_first():
    calls: list = []
    ok = fake_llm(80, calls)

    def run(prompt, effort, **kw):
        if len(calls) >= 1:
            raise RuntimeError("claude -p error: limit")
        return ok(prompt, effort, **kw)
    old = rv.llm.run
    rv.llm.run = run
    try:
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "PR.diff").write_text("")
            out = rv.run_reviewer(pathlib.Path(d), {"number": 1, "title": "t", "body": "b"}, f"{prompt_id()}@medium")
    finally:
        rv.llm.run = old
    assert [f["id"] for f in out["findings"]] == ["f1"] and "RuntimeError" in out["second"]["error"]


def test_rules_go_before_the_output_instructions():
    p = rv.prompt_template(prompt_id())[0]
    out = rv.insert_rules(p, "\nRULES\n")
    assert out.index("RULES") < out.index("Finish with") < out.index("```json")


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
    print("ok")
