"""The workspace an agent sees. Reviewer and judge get the SAME workspace; see docs/agent_context.md.

  <repo files at C>   full snapshot via `git archive`, no .git, so other commits cannot leak; agent
                      instruction files (CLAUDE.md, AGENTS.md, .claude/...) as on the base, not the PR
  PR.diff             git diff <base>..C
  PR_HISTORY.md       review discussion (replay: strictly before t0; live review: everything so far)
  _context/vllm/      only if the prompt declares `context: vllm`: the `vllm/` package of vLLM main
                      as of t0 (LMCache CI runs vLLM nightly), described in _context/README.md
  _context/dev_since_base.md  only if the prompt declares `context: dev` and such commits exist: commits
                      that landed on the base branch after the PR forked (up to t0) and touch the
                      PR's files, with their diff (see add_dev)
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import pathlib
import shutil
import uuid
import subprocess
from collections.abc import Iterator

from .history import as_of, format_history
from .config import Config, get, REPO_URLS

TOOLS = "Read,Grep,Glob"


def git(repo: pathlib.Path, *a: str) -> str:
    """Run git in `repo`, return stdout, raise on failure."""
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True, text=True).stdout


@contextlib.contextmanager
def git_lock(path: pathlib.Path) -> Iterator[None]:
    """Hold <path>.lock: one process at a time clones into or fetches into the clone `path` (parallel reviews
    of a watch home share its clones; concurrent fetches of one ref fail with "cannot lock ref")."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def ensure_clone(cfg: Config, which: str) -> pathlib.Path:
    """cfg.<which> ("repo" | "vllm"), cloned (blobless: blobs come on demand) if it does not exist yet."""
    path = getattr(cfg, which)
    with git_lock(path):
        if not (path / ".git").exists() and not (path / "HEAD").exists():
            print(f"first use: cloning {REPO_URLS[which]} into {path} ...", flush=True)
            subprocess.run(["git", "clone", "-q", "--filter=blob:none", REPO_URLS[which], str(path)], check=True)
    return path


def pr_meta(raw: dict) -> dict:
    """Prompt fields shared by every agent: PR number, title, description."""
    return {"number": raw["number"], "title": raw["title"], "body": (raw.get("body") or "")[:4000]}


@contextlib.contextmanager
def build(cfg: Config, name: str, commit: str, base: str, history: str, context: tuple[str, ...] = (),
          at: str | None = None, base_tip: str | None = None) -> Iterator[pathlib.Path]:
    """Materialize a workspace under cfg.sandbox/<name>; removed on exit.

    `context`: extra sources ("vllm", "dev"), taken as of time `at` (ISO; None = now).
    `base_tip`: the base branch's tip at that time (needed for "dev").
    """
    wt = cfg.sandbox / name
    shutil.rmtree(wt, ignore_errors=True)
    wt.mkdir(parents=True)
    try:
        arch = subprocess.run(["git", "-C", str(cfg.repo), "archive", commit], check=True, capture_output=True)
        subprocess.run(["tar", "-x", "-C", str(wt)], input=arch.stdout, check=True)
        base_instructions(cfg, wt, base, commit)
        (wt / "PR.diff").write_text(git(cfg.repo, "diff", "-M", base, commit))
        (wt / "PR_HISTORY.md").write_text(history or "(no discussion yet)\n")
        if "vllm" in context:
            add_vllm(cfg, wt, at)
        if "dev" in context:
            add_dev(cfg, wt, base, base_tip, commit)
        yield wt
    finally:
        shutil.rmtree(wt, ignore_errors=True)


def base_instructions(cfg: Config, wt: pathlib.Path, base: str, commit: str) -> list[str]:
    """Put back the base's version of every agent instruction file the PR changes (CLAUDE.md, AGENTS.md,
    .claude/..., poison.INSTRUCTION_FILE), or remove it when the base has none: the reviewer reads those as
    its instructions, and the PR's author must not write them. PR.diff still shows the change, to review.

    Returns:
        the paths put back.
    """
    from .poison import INSTRUCTION_FILE
    out = []
    for f in git(cfg.repo, "diff", "--name-only", "-z", "--no-renames", base, commit).split("\0"):  # -z: unquoted
        if not f or not INSTRUCTION_FILE.search(f):
            continue
        p = wt / f
        old = subprocess.run(["git", "-C", str(cfg.repo), "show", f"{base}:{f}"], capture_output=True)
        if old.returncode == 0:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(old.stdout)
        elif p.exists():
            p.unlink()
        out.append(f)
    return out


def add_vllm(cfg: Config, wt: pathlib.Path, at: str | None) -> None:
    """Put vLLM main's `vllm/` package as of `at` into wt/_context/vllm/."""
    ensure_clone(cfg, "vllm")
    ref = git(cfg.vllm, "rev-list", "-1", *([f"--before={at}"] if at else []), "origin/main").strip()
    ctx = wt / "_context"
    ctx.mkdir()
    arch = subprocess.run(["git", "-C", str(cfg.vllm), "archive", ref, "vllm/"], check=True, capture_output=True)
    subprocess.run(["tar", "-x", "-C", str(ctx)], input=arch.stdout, check=True)
    date = git(cfg.vllm, "log", "-1", "--format=%cI", ref).strip()
    (ctx / "README.md").write_text(
        f"_context/vllm/ is the `vllm` Python package of vLLM main at {ref[:12]} ({date}), the latest\n"
        "commit before this review. LMCache CI installs vLLM nightly, so this is the vLLM the PR runs\n"
        "against. It is reference only; it is not part of the PR.\n")


DEV_DIFF_CAP = 150_000  # chars of diff kept in dev_since_base.md


def add_dev(cfg: Config, wt: pathlib.Path, base: str, tip: str, commit: str) -> None:
    """Write wt/_context/dev_since_base.md: what landed on the base branch after the PR forked
    (base..tip) in the files the PR touches. Lets the reviewer see code to reuse or conflicts.
    No file when no such commit exists, so the reviewer reads it only when it matters (since 2026-11-28;
    before, the file said "None of them touch the files this PR changes")."""
    files = [f for f in git(cfg.repo, "diff", "--name-only", base, commit).split("\n") if f]
    ctx = wt / "_context"
    ctx.mkdir(exist_ok=True)
    n_all = int(git(cfg.repo, "rev-list", "--count", f"{base}..{tip}").strip() or 0)
    log = git(cfg.repo, "log", "--format=- %h %as %s", f"{base}..{tip}", "--", *files).strip() if files else ""
    if not log:
        return
    diff = git(cfg.repo, "diff", "-M", base, tip, "--", *files)
    if len(diff) > DEV_DIFF_CAP:
        diff = diff[:DEV_DIFF_CAP] + "\n... (truncated)\n"
    (ctx / "dev_since_base.md").write_text(
        f"# Base branch since this PR forked\n\n{n_all} commits landed on the base branch between the PR's\n"
        f"merge-base ({base[:12]}) and its tip at review time ({tip[:12]}). Those touching the files this PR\n"
        "changes are below, then their combined diff on those files. The PR does not include these changes\n"
        "yet; it will have to rebase onto them.\n\n"
        + f"## Commits\n\n{log}\n\n## Diff on the PR's files\n\n```diff\n{diff}```\n")


@contextlib.contextmanager
def sample_workspace(cfg: Config, s: dict, tag: str, context: tuple[str, ...] = ()) -> Iterator[tuple[pathlib.Path, str]]:
    """Replay workspace for eval sample `s` (a samples.jsonl row): commit C, history before t0.

    Yields (path, base). `tag` separates concurrent users of one sample ("review", "judge").
    """
    dev_then = git(cfg.repo, "rev-list", "-1", f"--before={s['time']}", f"origin/{get('dataset', 'branch')}").strip()
    base = git(cfg.repo, "merge-base", dev_then, s["commit"]).strip()
    name = f"{s['pr']}-{s['commit'][:8]}-{tag}-{uuid.uuid4().hex[:6]}"  # unique: parallel runs may share a sample
    with build(cfg, name, s["commit"], base, s["history"], context, s["time"], dev_then) as wt:
        yield wt, base


def cached_pr(cfg: Config, pr: int, at: str | None = None) -> dict:
    """The raw PR stored in the dataset (eval only); with `at`, title and texts as they read then."""
    raw = json.loads((cfg.data / "raw" / "pr" / f"{pr}.json").read_text())
    return as_of(raw, at) if at else raw


def is_ancestor(repo: pathlib.Path, a: str, b: str) -> bool:
    """True if commit `a` is an ancestor of (or is) commit `b`."""
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b]).returncode == 0


def stack_parent(cfg: Config, raw: dict, commit: str) -> tuple[int | None, str, str]:
    """The open PR that PR `raw` is stacked on: one of its author's open PRs whose head is an ancestor of
    `commit` and not on the base branch. GitHub cannot base a fork's PR on another fork branch, so a stacked
    PR's base is the main branch and its diff holds every layer below it.

    Only a clear answer is used: with several such PRs, the nearest one (every other is its ancestor); when
    they are not in one line, none.

    Args:
        cfg: the clone (cfg.repo) with the PR head and base branch fetched.
        raw: the PR (github.fetch_pr).
        commit: the commit being reviewed.

    Returns:
        (parent PR number, its head sha, "") or (None, "", why there is none or it is unclear).
    """
    from . import github
    author, base_ref = (raw.get("author") or {}).get("login"), raw["baseRefName"]
    if not author:
        return None, "", "the PR has no author"
    q = f"repo:{github.REPO_OWNER}/{github.REPO_NAME} is:pr is:open author:{author}"
    nodes = github.gh_graphql(OPEN_PRS_Q, q=q)["search"]["nodes"]
    heads = {x["number"]: x["headRefOid"] for x in nodes if x and x["number"] != raw["number"]}
    if not heads:
        return None, "", ""
    with git_lock(cfg.repo):
        subprocess.run(["git", "-C", str(cfg.repo), "fetch", "-q", "origin",
                        *[f"+refs/pull/{n}/head:refs/remotes/pr/{n}" for n in heads]], capture_output=True)
    cands = {n: h for n, h in heads.items()
             if have_object(cfg.repo, h) and is_ancestor(cfg.repo, h, commit)
             and not is_ancestor(cfg.repo, h, f"origin/{base_ref}")}
    top = [n for n, h in cands.items() if all(is_ancestor(cfg.repo, o, h) for o in cands.values())]
    if len(top) == 1:
        return top[0], cands[top[0]], ""
    if cands:
        return None, "", f"open PRs {sorted(cands)} are all below it but not in one line"
    return None, "", ""


OPEN_PRS_Q = """
query($q: String!) {
  search(query: $q, type: ISSUE, first: 100) { nodes { ... on PullRequest { number headRefOid } } }
}"""


def have_object(repo: pathlib.Path, oid: str) -> bool:
    """True if commit `oid` is in the clone."""
    return subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{oid}^{{commit}}"],
                          capture_output=True).returncode == 0


def resolve_base(cfg: Config, raw: dict, commit: str, spec: str = "auto") -> tuple[str, dict]:
    """The commit a live review diffs against, and where it comes from.

    Args:
        cfg: the clone, with the PR head and base branch fetched.
        raw: the PR.
        commit: the commit being reviewed.
        spec: "auto" (the PR it is stacked on, see stack_parent, else the base branch), "branch" (the base
            branch: where the PR forked from it), a PR number (that PR's head) or a commit.

    Returns:
        (base sha, {"kind": "branch" | "pr" | "commit", "pr": parent PR (kind pr), "auto": bool, "note": str}).

    Raises:
        ValueError: If a given PR's head or commit is not an ancestor of `commit`.
    """
    base_ref = raw["baseRefName"]
    branch = git(cfg.repo, "merge-base", f"origin/{base_ref}", commit).strip()
    if spec == "branch":
        return branch, {"kind": "branch", "auto": False, "note": ""}
    if spec == "auto":
        n, head, why = stack_parent(cfg, raw, commit)
        if n is None:
            return branch, {"kind": "branch", "auto": True, "note": why}
        return head, {"kind": "pr", "pr": n, "auto": True, "note": ""}
    if spec.isdigit():
        n = int(spec)
        with git_lock(cfg.repo):
            git(cfg.repo, "fetch", "-q", "origin", f"+refs/pull/{n}/head:refs/remotes/pr/{n}")
        sha, kind = git(cfg.repo, "rev-parse", f"refs/remotes/pr/{n}").strip(), {"kind": "pr", "pr": n}
    else:
        sha, kind = git(cfg.repo, "rev-parse", "--verify", f"{spec}^{{commit}}").strip(), {"kind": "commit"}
    if not is_ancestor(cfg.repo, sha, commit):
        raise ValueError(f"base {spec} ({sha[:10]}) is not an ancestor of the reviewed commit {commit[:10]}")
    return sha, {**kind, "auto": False, "note": ""}


LOCAL_HISTORY = "(no discussion: a local branch, not a pull request yet)\n"


@contextlib.contextmanager
def local_workspace(cfg: Config, src: pathlib.Path, commit: str = "HEAD", base: str | None = None,
                    context: tuple[str, ...] = ()) -> Iterator[tuple[pathlib.Path, str, str, dict]]:
    """Workspace for reviewing a local branch that has no PR: `commit` of the git checkout `src` against
    `base` (a ref or sha of `src`; default: where it forked from the base branch, [dataset] branch, as on
    GitHub now). Its commits are pushed into cfg.repo under refs/lmreview-local/ (the clone cannot fetch
    an unadvertised sha from a local repository).

    Yields:
        (path, commit sha, base sha, a PR-like dict: number 0, title and description from the commits).

    Raises:
        ValueError: If `base` is not an ancestor of `commit`.
    """
    ensure_clone(cfg, "repo")
    sha = git(src, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    base_sha = git(src, "rev-parse", "--verify", f"{base}^{{commit}}").strip() if base else None
    branch = get("dataset", "branch")
    with git_lock(cfg.repo):
        git(cfg.repo, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}")
        refs = [f"+{sha}:refs/lmreview-local/head"] + ([f"+{base_sha}:refs/lmreview-local/base"] if base_sha else [])
        git(src, "push", "-q", "--no-verify", str(cfg.repo.resolve()), *refs)
    if base_sha is None:
        base_sha = git(cfg.repo, "merge-base", f"origin/{branch}", sha).strip()
    elif not is_ancestor(cfg.repo, base_sha, sha):
        raise ValueError(f"base {base} ({base_sha[:10]}) is not an ancestor of {commit} ({sha[:10]})")
    log = git(cfg.repo, "log", "--reverse", "--format=%s%n%n%b", f"{base_sha}..{sha}").strip()
    name = git(src, "rev-parse", "--abbrev-ref", "HEAD").strip() if commit == "HEAD" else commit
    subjects = git(cfg.repo, "log", "--reverse", "--format=%s", f"{base_sha}..{sha}").splitlines()
    raw = {"number": 0, "title": f"local branch {name}" + (f": {subjects[-1]}" if subjects else ""),
           "body": "The commits of this branch (no PR yet):\n\n" + log, "author": None, "baseRefName": branch}
    with build(cfg, f"local-{sha[:8]}-{uuid.uuid4().hex[:6]}", sha, base_sha, LOCAL_HISTORY, context,
               base_tip=git(cfg.repo, "rev-parse", f"origin/{branch}").strip()) as wt:
        yield wt, sha, base_sha, raw


@contextlib.contextmanager
def live_workspace(cfg: Config, raw: dict, commit: str | None = None, context: tuple[str, ...] = (),
                   base_spec: str = "auto") -> Iterator[tuple[pathlib.Path, str, str, dict]]:
    """Workspace for reviewing a PR now: its head (or `commit`) vs its base (resolve_base: by default the
    PR it is stacked on, else its base branch), full history.

    Fetches the PR head and base branch into cfg.repo first. Yields (path, commit, base, where base comes from).
    """
    n, base_ref = raw["number"], raw["baseRefName"]
    ensure_clone(cfg, "repo")
    with git_lock(cfg.repo):
        git(cfg.repo, "fetch", "-q", "origin", f"+refs/pull/{n}/head:refs/remotes/pr/{n}",
            f"+refs/heads/{base_ref}:refs/remotes/origin/{base_ref}")
    commit = commit or raw["headRefOid"]
    base, base_from = resolve_base(cfg, raw, commit, base_spec)
    if "vllm" in context:
        with git_lock(ensure_clone(cfg, "vllm")):
            git(cfg.vllm, "fetch", "-q", "origin", "main")
    with build(cfg, f"live-{n}-{commit[:8]}-{uuid.uuid4().hex[:6]}", commit, base, format_history(raw), context,
               base_tip=git(cfg.repo, "rev-parse", f"origin/{base_ref}").strip()) as wt:
        yield wt, commit, base, base_from
