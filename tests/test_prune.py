"""lmreview prune: which judged findings count toward an entry's precision."""
import json
import pathlib
import tempfile

import lmreview.state as st
from lmreview.config import Config

BOOK = [{"id": "a", "when": "w", "expect": "e", "evidence": [111]},
        {"id": "b", "when": "w2", "expect": "e2", "evidence": [222]}]


def sample(data: pathlib.Path, rv: str, key: str, gold: list, ai: list, human: list, findings: list) -> None:
    """Write one judged run (scores + runs) of reviewer `rv` on sample `key`."""
    for d, obj in (("scores", {"gold_ids": gold, "ai": ai, "human": human}), ("runs", {"findings": findings})):
        (data / d / rv).mkdir(parents=True, exist_ok=True)
        (data / d / rv / f"{key}.json").write_text(json.dumps(obj))


def test_precision_counts_only_other_samples_and_current_text() -> None:
    """Not counted: an entry's source samples, test-split samples, runs of a book with an older text of the entry."""
    old = st.load_book, st.head
    st.load_book = lambda name: [dict(r, when="old") if name == "v0002" and r["id"] == "a" else r for r in BOOK]
    st.head = lambda: 3
    try:
        with tempfile.TemporaryDirectory() as d:
            data = pathlib.Path(d)
            (data / "dataset").mkdir()
            (data / "dataset" / "samples.jsonl").write_text(json.dumps({"pr": 9, "commit": "c" * 40, "split": "test"}) + "\n")
            f = lambda i, rule: {"id": i, "rule": rule}  # noqa: E731
            sample(data, "p1+v0003@medium-ro", "1-aaaaaaaa", [999], [{"id": "r1", "valid": False}, {"id": "r2", "valid": True}],
                   [{"severity": "minor", "matched_ai": ["r2"]}], [f("r1", "a"), f("r2", "b")])
            sample(data, "p1+v0003@medium-ro", "2-bbbbbbbb", [111], [{"id": "r1", "valid": False}], [], [f("r1", "a")])  # a's source
            sample(data, "p1+v0003@medium-ro", "9-cccccccc", [5], [{"id": "r1", "valid": False}], [], [f("r1", "a")])  # test split
            sample(data, "p1+v0002@medium-ro", "3-dddddddd", [5], [{"id": "r1", "valid": False}], [], [f("r1", "a")])  # old text
            out = st.rule_precision(Config(data=data))
    finally:
        st.load_book, st.head = old
    assert out == {"a": {"n": 1, "invalid": 1, "human": []}, "b": {"n": 1, "invalid": 0, "human": ["minor"]}}, out


if __name__ == "__main__":
    test_precision_counts_only_other_samples_and_current_text()
    print("ok")
