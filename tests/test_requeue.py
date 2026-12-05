"""book requeue: parked points go back to to_distill by hand, with a fresh attempt budget and the reason."""

import json

import pytest

from lmreview import learn, state


def _rows(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "STATE", tmp_path)
    monkeypatch.setattr(learn, "head", lambda: 57)
    rows = [{"comment": "9:1", "pr": 1, "commit": "c", "status": "needs_human", "tries": [{}, {}, {}]},
            {"comment": "9:2", "pr": 1, "commit": "c", "status": "covered", "tries": []},
            {"comment": 8, "pr": 1, "commit": "c", "status": "not_rulable", "tries": [{}]}]
    (tmp_path / "ledger.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_requeue_parked_points(tmp_path, monkeypatch):
    _rows(tmp_path, monkeypatch)
    assert learn.requeue(["9", "8"], "rule check could not read the diff") == ["9:1", "8"]
    rows = state.ledger()
    r = rows["9:1"]
    assert r["status"] == "to_distill" and learn.counted_tries(r) == 0
    assert r["requeued"]["why"] == "rule check could not read the diff"
    assert rows[8]["status"] == "to_distill" and rows["9:2"]["status"] == "covered"


def test_requeue_refuses_unknown_or_no_reason(tmp_path, monkeypatch):
    _rows(tmp_path, monkeypatch)
    with pytest.raises(ValueError):
        learn.requeue(["9:2"], "covered is not parked")
    with pytest.raises(ValueError):
        learn.requeue(["9:1"], " ")
    assert state.ledger()["9:1"]["status"] == "needs_human"
