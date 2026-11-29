"""Every prompt that rates findings uses the same severity scale, and an unwritten rule violation takes
the severity of the human points the rule was learned from."""
import pathlib
import re

import lmreview.reviewer as rv

P = pathlib.Path(rv.__file__).parent / "prompts"


def scale(text: str) -> str:
    """The severity block of a prompt (from its heading to the nit line)."""
    m = re.search(r'Severity, the same scale for every finding.*?\n- "nit":[^\n]*\n', text, re.S)
    assert m, "no severity scale"
    return m.group(0)


def test_one_scale_in_every_prompt() -> None:
    """Main review and rule check, LMCache and generic: the same text."""
    texts = [scale((P / f).read_text()) for f in ("reviewer.md", "rulecheck.md", "generic/reviewer.md",
                                                   "generic/rulecheck.md")]
    assert len(set(texts)) == 1


def test_unfiled_violation_takes_the_rule_severity() -> None:
    """A violation judged but not written up: the rule's learned severity, else minor."""
    vs = [{"rule": "a1", "violated": True, "why": "x"}, {"rule": "b2", "violated": True, "why": "y"}]
    out = rv._unfiled(vs, [], {"a1": "major"})
    assert [(f["rule"], f["severity"]) for f in out] == [("a1", "major"), ("b2", "minor")]


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_"):
            f()
    print("ok")
