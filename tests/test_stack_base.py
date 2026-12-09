"""A stacked PR is reviewed against the head of the open PR it sits on (workspace.resolve_base)."""

import pathlib
import subprocess

import pytest

from lmreview import github, workspace
from lmreview.config import Config
from lmreview.ghreview import base_text


def _git(repo: pathlib.Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: pathlib.Path, name: str) -> str:
    (repo / name).write_text(name)
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def stack(tmp_path, monkeypatch):
    """dev: d0; a stack d0 <- p1 <- p2 <- c; a side branch d0 <- s; dev later merges nothing of the stack."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    d0 = _commit(repo, "d0")
    p1, p2, c = _commit(repo, "p1"), _commit(repo, "p2"), _commit(repo, "c")
    _git(repo, "checkout", "-q", "-b", "side", d0)
    s = _commit(repo, "s")
    _git(repo, "update-ref", "refs/remotes/origin/dev", d0)
    shas = {"d0": d0, "p1": p1, "p2": p2, "c": c, "s": s}

    def open_prs(heads: dict[int, str]) -> None:
        nodes = [{"number": n, "headRefOid": h} for n, h in heads.items()]
        monkeypatch.setattr(github, "gh_graphql", lambda *a, **v: {"search": {"nodes": nodes}})

    raw = {"number": 30, "author": {"login": "a"}, "baseRefName": "dev"}
    return Config(repo=repo), raw, shas, open_prs


def test_auto_takes_the_nearest_parent(stack):
    cfg, raw, s, open_prs = stack
    open_prs({10: s["p1"], 20: s["p2"], 40: s["s"], 30: s["c"]})
    base, bf = workspace.resolve_base(cfg, raw, s["c"])
    assert (base, bf["kind"], bf["pr"], bf["auto"]) == (s["p2"], "pr", 20, True)
    assert "#20" in base_text({"base": base, "base_from": bf})


def test_auto_falls_back_to_the_branch(stack):
    cfg, raw, s, open_prs = stack
    open_prs({40: s["s"]})  # not below the reviewed commit
    base, bf = workspace.resolve_base(cfg, raw, s["c"])
    assert (base, bf["kind"], bf["note"]) == (s["d0"], "branch", "")
    assert base_text({"base": base, "base_from": bf}) == ""


def test_parent_already_on_the_branch_is_not_a_base(stack):
    cfg, raw, s, open_prs = stack
    _git(cfg.repo, "update-ref", "refs/remotes/origin/dev", s["p1"])  # p1 landed
    open_prs({10: s["p1"]})
    base, bf = workspace.resolve_base(cfg, raw, s["c"])
    assert (base, bf["kind"]) == (s["p1"], "branch")  # the merge-base, not "PR #10"


def test_explicit_base_must_be_below(stack):
    cfg, raw, s, _ = stack
    assert workspace.resolve_base(cfg, raw, s["c"], s["p1"])[1]["kind"] == "commit"
    assert workspace.resolve_base(cfg, raw, s["c"], "branch")[0] == s["d0"]
    with pytest.raises(ValueError):
        workspace.resolve_base(cfg, raw, s["c"], s["s"])
