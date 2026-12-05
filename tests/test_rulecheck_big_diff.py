"""rulecheck_context: a diff that fits is inlined as before; a larger one is left to read with tools."""

from lmreview import reviewer


def _file(path: str, n: int) -> str:
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1,1 +1,{n} @@\n-y\n" + "+x\n" * n


def test_small_diff_inlined_without_tools(tmp_path):
    d = _file("a.py", 10)
    (tmp_path / "PR.diff").write_text(d)
    ctx, big = reviewer.rulecheck_context(tmp_path)
    assert not big and ctx.startswith("# PR.diff\n```diff\n" + d)


def test_big_diff_listed_and_read_with_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(reviewer, "DIFF_CHARS", 100)
    (tmp_path / "PR.diff").write_text(_file("src/a.py", 30) + _file("tests/t.py", 5))
    ctx, big = reviewer.rulecheck_context(tmp_path)
    assert big and reviewer.BIG_DIFF in ctx
    assert "src/a.py +30 -1\ntests/t.py +5 -1" in ctx and "+x" not in ctx
