"""--local: a branch with no PR is reviewed from a local checkout (workspace.local_workspace)."""

import pathlib
import subprocess

import pytest

from lmreview import workspace
from lmreview.config import Config


def _git(repo: pathlib.Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo: pathlib.Path, name: str, msg: str) -> str:
    (repo / name).write_text(name + "\n")
    _git(repo, "add", name)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """upstream (dev: d0), lmreview's clone of it, and a local checkout with two unpushed commits."""
    up = tmp_path / "up"
    up.mkdir()
    _git(up, "init", "-q", "-b", "dev")
    d0 = _commit(up, "d0.py", "base")
    clone, src = tmp_path / "clone", tmp_path / "src"
    subprocess.run(["git", "clone", "-q", str(up), str(clone)], check=True)
    subprocess.run(["git", "clone", "-q", str(up), str(src)], check=True)
    _git(src, "checkout", "-q", "-b", "feat")
    a = _commit(src, "a.py", "Add a\n\nWhy a.")
    b = _commit(src, "b.py", "Add b")
    monkeypatch.setattr(workspace, "ensure_clone", lambda cfg, which: cfg.repo)
    return Config(repo=clone, sandbox=tmp_path / "sb"), src, {"d0": d0, "a": a, "b": b}


def test_local_branch_against_its_fork_point(repos):
    cfg, src, s = repos
    with workspace.local_workspace(cfg, src) as (wt, sha, base, raw):
        diff = (wt / "PR.diff").read_text()
        assert (sha, base) == (s["b"], s["d0"])
        assert "a.py" in diff and "b.py" in diff and "d0.py" not in diff
        assert raw["number"] == 0 and raw["title"] == "local branch feat: Add b"
        assert "Add a\n\nWhy a." in raw["body"] and (wt / "PR_HISTORY.md").read_text() == workspace.LOCAL_HISTORY


def test_local_base_is_a_local_ref(repos):
    cfg, src, s = repos
    with workspace.local_workspace(cfg, src, base=s["a"]) as (wt, sha, base, _):
        diff = (wt / "PR.diff").read_text()
        assert base == s["a"] and "b.py" in diff and "a.py" not in diff
    with pytest.raises(ValueError):
        with workspace.local_workspace(cfg, src, commit=s["a"], base=s["b"]):
            pass
