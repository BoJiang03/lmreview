"""`lmreview sync`: bring the dataset up to date with GitHub. Read-only on GitHub; no LLM.

  1. list PRs updated since the last sync (created on/after the dataset start) and re-fetch them
  2. git fetch the main branch ([dataset] branch) and every commit the reviews refer to
  3. rebuild prs.jsonl / comments.jsonl / samples.jsonl (split by creation date: [dataset] in config.toml)
"""

from __future__ import annotations

import collections as C
import contextlib
import datetime as dt
import io
import json
import subprocess

from . import dataset
from .config import Config
from .github import PR_Q, REPO_NAME, REPO_OWNER, fetch_edits, gh_graphql
from .settings import get
from .workspace import ensure_clone

SEARCH_Q = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 100, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { number } }
  }
}"""


def updated_prs(since: str) -> list[int]:
    """PRs created on/after [dataset] start and updated on/after `since` (ISO date or time)."""
    q = f"repo:{REPO_OWNER}/{REPO_NAME} is:pr created:>={get('dataset', 'start')} updated:>={since}"
    nums, after = set(), None
    while True:
        d = gh_graphql(SEARCH_Q, q=q, after=after)["search"]
        nums.update(n["number"] for n in d["nodes"] if n)
        if not d["pageInfo"]["hasNextPage"]:
            return sorted(nums)
        after = d["pageInfo"]["endCursor"]


def fetch(cfg: Config, n: int) -> None:
    """(Re-)fetch PR `n` into <data>/raw/pr/<n>.json."""
    pr = gh_graphql(PR_Q, owner=REPO_OWNER, name=REPO_NAME, n=n)["repository"]["pullRequest"]
    pr["_edits"] = fetch_edits(n)  # so replays can show texts as they read at review time
    pr["_fetched_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    path = cfg.data / "raw" / "pr" / f"{n}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(pr))
    tmp.rename(path)


def sync(since: str | None = None, cfg: Config | None = None) -> str:
    """Run the three steps; returns a one-paragraph summary."""
    cfg = cfg or Config()
    state = cfg.data / "raw" / "sync_state.json"
    (cfg.data / "raw" / "pr").mkdir(parents=True, exist_ok=True)  # a new home may collect no PR yet
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    if since is None:
        raws = list((cfg.data / "raw" / "pr").glob("*.json"))
        if state.exists():
            since = json.loads(state.read_text())["last"]
        elif raws:  # first sync over data collected otherwise: from the oldest fetch time in it
            since = min(json.loads(p.read_text())["_fetched_at"] for p in raws)
        else:  # nothing collected yet: every PR since the dataset start
            since = str(get("dataset", "start"))
        since = since[:19].rstrip("Z")
    nums = updated_prs(since)
    print(f"{len(nums)} PRs updated since {since}", flush=True)
    for i, n in enumerate(nums, 1):
        try:
            fetch(cfg, n)
        except Exception as e:  # keep going
            print(f"  FAIL #{n}: {e}", flush=True)
        if i % 50 == 0:
            print(f"  {i}/{len(nums)}", flush=True)
    ensure_clone(cfg, "repo")
    branch = get("dataset", "branch")
    subprocess.run(["git", "-C", str(cfg.repo), "fetch", "-q", "origin",
                    f"+refs/heads/{branch}:refs/remotes/origin/{branch}"], check=True)
    with contextlib.redirect_stdout(io.StringIO()):
        dataset.fetch_commits(cfg)
        dataset.derive(cfg)
        dataset.build_samples(cfg)
    state.write_text(json.dumps({"last": now}))
    ss = [json.loads(l) for l in (cfg.data / "dataset" / "samples.jsonl").open()]
    return f"synced {len(nums)} PRs; samples by split: {dict(C.Counter(s['split'] for s in ss))}"
