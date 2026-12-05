"""Manual comments (<state>/manual_comments.jsonl) become gold of the commit they name."""

import json

import pytest

from lmreview import dataset, state
from lmreview.config import Config

SHA = "a" * 40
ROW = {"id": dataset.MANUAL_ID_BASE + 1, "pr": 7, "commit": SHA, "path": "x.py", "line": 3,
       "author": "alice", "created": "2026-12-05T03:40:00Z", "body": "What guarantees this layout?"}


def _state(tmp_path, monkeypatch, rows):
    monkeypatch.setattr(state, "STATE", tmp_path)
    (tmp_path / "manual_comments.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_rows_are_checked(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch, [ROW])
    assert dataset.manual_comments() == [ROW]
    for bad in ({**ROW, "id": 5}, {**ROW, "commit": "abc"}, {k: v for k, v in ROW.items() if k != "body"}):
        _state(tmp_path, monkeypatch, [bad])
        with pytest.raises(ValueError):
            dataset.manual_comments()


def test_manual_comment_is_gold_of_its_commit(tmp_path, monkeypatch):
    """A manual comment is gold even by the PR's author, on the commit it names (not GitHub's review head)."""
    ds = tmp_path / "data" / "dataset"
    ds.mkdir(parents=True)
    (ds / "prs.jsonl").write_text(json.dumps({"pr": 7, "split": "train"}) + "\n")
    c = {**ROW, "kind": "inline", "source": "manual", "is_bot": False, "is_pr_author": False}
    (ds / "comments.jsonl").write_text(json.dumps(c) + "\n")
    (tmp_path / "data" / "raw" / "pr").mkdir(parents=True)
    (tmp_path / "data" / "raw" / "pr" / "7.json").write_text("{}")

    def no_commit_at(*a):
        raise AssertionError("commit_at must not move a manual comment")

    monkeypatch.setattr(dataset, "commit_at", no_commit_at)
    monkeypatch.setattr(dataset, "history", lambda *a: "")
    dataset.build_samples(Config(data=tmp_path / "data", repo=tmp_path))
    (s,) = [json.loads(l) for l in (ds / "samples.jsonl").open()]
    assert (s["pr"], s["commit"], s["gold_ids"], s["reviewers"]) == (7, SHA, [ROW["id"]], ["alice"])
