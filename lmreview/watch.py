"""`lmreview watch`: follow a GitHub repository with the logged-in `gh` and `claude` CLIs.

Each cycle, per repository:

  review  every open PR whose head changed since its last review is reviewed once (`lmreview review`);
          the review is kept in <home>/reviews/, and with `post` on posted as a GitHub review: a summary
          and an inline comment per finding on the diff (ghreview.py)
  learn   `lmreview sync` collects the human reviews; every sample (PR, commit a human reviewed) that
          has settled is learned from with `lmreview round PR:commit`. A sample settles when the PR is
          closed, the commit is no longer its head, or no human commented on it for `settle_hours`.

Each repository has its own home, <[paths] watch>/<owner>__<name>/, so repositories never share a
clone, a dataset, a cache or a book:

  watch.json    settings and progress (reviewed heads, learned samples, spend)
  config.toml   settings overlay ($LMREVIEW_CONFIG): the main branch, [dataset] dates that make every
                PR created since `since` a train sample, and for a project other than LMCache its
                [project] (name, GitHub description) and [paths] prompts
  prompts/      reviewer.md / rulecheck.md / rulepick.md of a project other than LMCache: rendered from
                lmreview/prompts/generic/ (or a dir given to `add`), and the user's to edit
  state/        the book ($LMREVIEW_STATE, lmreview/state/ layout); `add` starts it at v0001
  data/         dataset, runs, scores, logs ($LMREVIEW_DATA)
  repo/         the clone ($LMREVIEW_REPO)
  reviews/      <pr>-<commit8>.json / .md
  logs/         one log per review / sync / round

Steps run as `python -m lmreview ...` with those variables set (the modules read them at import).
Only samples from `learn_from` on (the time the repository was added, unless --backfill) are learned:
the dataset keeps older PRs as context, but learning from all of them at once would be one large paid
batch nobody asked for.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Iterator

from .config import _CACHE, get
from . import ghreview, github, handoff
from .github import gh_graphql

PKG_ROOT = pathlib.Path(__file__).resolve().parent.parent  # what `python -m lmreview` needs on PYTHONPATH
GENERIC = pathlib.Path(__file__).resolve().parent / "prompts" / "generic"
PROMPT_FILES = ("reviewer.md", "rulecheck.md", "rulepick.md")
# the files a project other than LMCache greps for SYMBOLS ([project] source_globs)
SOURCE_GLOBS = ["*.py", "*.pyi", "*.c", "*.cc", "*.cpp", "*.cu", "*.cuh", "*.h", "*.hpp", "*.rs", "*.go", "*.java",
                "*.kt", "*.scala", "*.js", "*.jsx", "*.ts", "*.tsx", "*.mjs", "*.rb", "*.php", "*.cs", "*.swift",
                "*.m", "*.sh", "*.sql", "*.proto", "*.md", "*.rst", "*.toml", "*.yaml", "*.yml", "*.json"]
DEFAULTS = {"review": True, "learn": True, "post": False, "drafts": False, "settle_hours": 24.0,
            "deep_label": "lmreview-deep", "deep": 5,  # a PR with this label gets a deep review (None: never)
            "max_reviews": 10,  # reviews started per cycle, all at once (each a separate process)
            # a cycle reviews a head only once the PR has been quiet this long (no new commit): an author still
            # pushing gets one review of where they stop, not one per push. Asked reviews do not wait
            "quiet_minutes": 30,
            "max_learn": 3, "round_cost": None,
            # stopping (handoff.py): rounds before a PR still holding a blocker/major goes to people (0: never)
            "max_rounds": 5,
            # the PRs a cycle reviews: created in [review_from, review_to) (ISO UTC; None: open-ended). The same
            # range as `watch review --from/--to`; review_to None follows new PRs from review_from on
            "review_from": None, "review_to": None,
            "book_repo": None}     # owner/name of a public repository to publish the rulebook to (branch BOOK_BRANCH),
                                   # so a posted review links its rules; None: not published, not linked
BOOK_BRANCH = "rulebooks"
ASK_LABEL = "lmreview-review"  # a PR labeled so is reviewed in the next cycle (the label is then removed)
ASK_CMD = re.compile(r"\s*/lmreview\s+(review|deep)\b")  # a comment asking for a review now
MAINTAINERS = {"admin", "maintain"}  # whose asks count (their role on the repository): not authors with write access
MAX_FAILS = 3  # review attempts on one head before it is skipped until the PR is pushed again

OPEN_Q = """
query($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 100, after: $after, orderBy: {field: UPDATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes { number title isDraft headRefOid createdAt updatedAt baseRefName author { login __typename }
              labels(first: 30) { nodes { name } }
              commits(last: 1) { nodes { commit { committedDate } } }
              comments(last: 30) { nodes { databaseId body createdAt authorAssociation author { login } } }
              timelineItems(last: 20, itemTypes: [LABELED_EVENT]) {
                nodes { ... on LabeledEvent { createdAt label { name } actor { login } } } } }
    }
  }
}"""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _iso(t: dt.datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _parse(t: str) -> dt.datetime:
    return dt.datetime.fromisoformat(t.replace("Z", "+00:00"))


def root() -> pathlib.Path:
    """Where the homes are: $LMREVIEW_WATCH, else [paths] watch, else ~/.cache/lmreview/watch."""
    return pathlib.Path(os.environ.get("LMREVIEW_WATCH") or get("paths", "watch") or _CACHE / "watch")


def check_repo(repo: str) -> str:
    """`repo` as owner/name; raises ValueError on anything else."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo or ""):
        raise ValueError(f"expected OWNER/NAME, got {repo!r}")
    return repo


def home_of(repo: str) -> pathlib.Path:
    """The home of `repo` (owner/name)."""
    return root() / check_repo(repo).replace("/", "__")


def homes() -> list[pathlib.Path]:
    """Every home that has a watch.json."""
    r = root()
    return sorted(p.parent for p in r.glob("*/watch.json")) if r.exists() else []


def load(home: pathlib.Path) -> dict:
    """watch.json of `home`, with any settings it lacks at their defaults."""
    w = json.loads((home / "watch.json").read_text())
    w["settings"] = {**DEFAULTS, **w.get("settings", {})}
    return w


def save(home: pathlib.Path, w: dict) -> None:
    """Write watch.json atomically."""
    tmp = home / "watch.json.tmp"
    tmp.write_text(json.dumps(w, indent=1, sort_keys=True) + "\n")
    tmp.replace(home / "watch.json")


@contextlib.contextmanager
def lock(home: pathlib.Path, wait: bool = False) -> Iterator[None]:
    """One watcher per home at a time. `wait`: wait for the one holding it (a cycle in progress) instead of failing."""
    with open(home / "watch.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not wait:
                raise RuntimeError(f"another `lmreview watch` holds {home / 'watch.lock'}") from None
            print(f"waiting for the watcher's cycle on {home.name} to finish ...", flush=True)
            fcntl.flock(f, fcntl.LOCK_EX)
        yield


def env_for(home: pathlib.Path, repo: str) -> dict[str, str]:
    """The environment that points lmreview at this home."""
    env = dict(os.environ)
    env.update(LMREVIEW_GH_REPO=repo, LMREVIEW_REPO=str(home / "repo"), LMREVIEW_DATA=str(home / "data"),
               LMREVIEW_STATE=str(home / "state"), LMREVIEW_CONFIG=str(home / "config.toml"),
               PYTHONPATH=str(PKG_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""))
    w = load(home) if (home / "watch.json").exists() else {"settings": {}}
    if w["settings"].get("book_repo"):
        env["LMREVIEW_BOOK_URL"] = book_url(home, w["settings"]["book_repo"])
    else:
        env.pop("LMREVIEW_BOOK_URL", None)
    return env


def book_url(home: pathlib.Path, book_repo: str) -> str:
    """Where this home's rulebook versions are published: <url>/<vNNNN>.md (<owner>/<name>/ of the repository
    reviewed, on BOOK_BRANCH)."""
    return f"https://github.com/{book_repo}/blob/{BOOK_BRANCH}/{load(home)['repo']}"


BOOK_README = """# Team review rules

The rules an AI reviewer (lmreview) checks pull requests against, one book per repository:
`<owner>/<repo>/vNNNN.md`. Each rule was learned from that team's own review comments, which are listed
under it. A version is written once and never changed, so a review's links keep pointing at the rules it used.

This branch holds only these pages; the reviewer's code is on the default branch.
"""


def _orphan_branch(repo: str, api) -> None:
    """Create BOOK_BRANCH in `repo` as an orphan branch holding only BOOK_README (no code, no shared history)."""
    def post(path: str, body: dict) -> dict:
        p = subprocess.run(["gh", "api", "-X", "POST", f"repos/{repo}/{path}", "--input", "-"], input=json.dumps(body),
                           capture_output=True, text=True)
        if p.returncode:
            raise RuntimeError(f"cannot create branch {BOOK_BRANCH} in {repo}: {p.stderr.strip()[:200]}")
        return json.loads(p.stdout)
    tree = post("git/trees", {"tree": [{"path": "README.md", "mode": "100644", "type": "blob", "content": BOOK_README}]})
    commit = post("git/commits", {"message": "rulebooks: published team review rules", "tree": tree["sha"], "parents": []})
    post("git/refs", {"ref": f"refs/heads/{BOOK_BRANCH}", "sha": commit["sha"]})


def publish_book(home: pathlib.Path, w: dict) -> str:
    """Publish the book in use of `home` to [book_repo] (branch BOOK_BRANCH, <owner>/<name>/<vNNNN>.md) if it is
    not there yet: a version's page is written once and never changed, so a review's links keep pointing at
    the rules it used. Returns what was done."""
    import base64
    repo = w["settings"].get("book_repo")
    if not repo:
        return ""
    v = f"v{json.loads((home / 'state' / 'HEAD.json').read_text())['version']:04d}"
    path = f"{w['repo']}/{v}.md"
    if path in w.setdefault("published", []):
        return ""
    api = lambda *a: subprocess.run(["gh", "api", *a], capture_output=True, text=True)  # noqa: E731
    if api(f"repos/{repo}/contents/{path}?ref={BOOK_BRANCH}").returncode == 0:  # published by an earlier run
        w["published"].append(path)
        return ""
    if api(f"repos/{repo}/git/ref/heads/{BOOK_BRANCH}").returncode:  # first publish: an orphan branch of rulebooks only
        _orphan_branch(repo, api)
    code = ("import sys; from lmreview.provenance import public_book; from lmreview.state import book_label; "
            "print(public_book(sys.argv[1], book_label(sys.argv[1])))")
    md = subprocess.run([sys.executable, "-c", code, v], env=env_for(home, w["repo"]), capture_output=True, text=True,
                        check=True).stdout
    p = api("-X", "PUT", f"repos/{repo}/contents/{path}", "-f", f"message=rulebook {w['repo']} {v}",
            "-f", f"branch={BOOK_BRANCH}", "-f", f"content={base64.b64encode(md.encode()).decode()}")
    if p.returncode:
        raise RuntimeError(f"cannot publish {path} to {repo}: {p.stderr.strip()[:200]}")
    w["published"].append(path)
    return f"published {book_url(home, repo)}/{v}.md"


def lmreview(home: pathlib.Path, repo: str, args: list[str], log: str) -> tuple[int, str]:
    """Run `python -m lmreview <args>` for this home; its output goes to <home>/logs/<time>-<log>.log.

    Returns:
        (exit code, the output).
    """
    (home / "logs").mkdir(exist_ok=True)
    path = home / "logs" / f"{_now():%Y%m%d-%H%M%S}-{log}.log"
    with open(path, "w") as f:
        p = subprocess.run([sys.executable, "-m", "lmreview", *args], env=env_for(home, repo),
                           stdout=f, stderr=subprocess.STDOUT, text=True)
    return p.returncode, path.read_text()


def _toml(s: str) -> str:
    """`s` as a TOML basic string (JSON's escapes are TOML's)."""
    return json.dumps(s, ensure_ascii=False)


def overlay(branch: str, since: str, project: tuple[str, str] | None = None, prompts: pathlib.Path | None = None) -> str:
    """config.toml of a home: PRs created from `since` on are collected and are all train samples;
    `project` (name, one-line description) and `prompts` for a project other than LMCache."""
    out = (f"# lmreview watch: settings of this repository on top of lmreview/config.toml\n"
           f"[dataset]\nstart = {_toml(since)}\nbranch = {_toml(branch)}\n"
           f"train_before = {_toml(since)}\ntest_before = {_toml(since)}\nafter = \"train\"\n")
    if project:
        out += (f"\n[project]\nname = {_toml(project[0])}\nabout = {_toml(project[1])}\n"
                f"source_globs = {json.dumps(SOURCE_GLOBS)}\n")
    if prompts:
        out += f"\n[paths]\nprompts = {_toml(str(prompts))}\n"
    return out


def render_prompts(src: pathlib.Path, dst: pathlib.Path, name: str, about: str) -> None:
    """Copy the three prompts from `src` to `dst`, with @PROJECT@ / @ABOUT@ filled in."""
    dst.mkdir(parents=True, exist_ok=True)
    for f in PROMPT_FILES:
        text = (src / f).read_text()
        (dst / f).write_text(text.replace("@PROJECT@", name).replace("@ABOUT@", f" ({about})" if about else ""))


def preflight() -> list[str]:
    """What is missing to run the steps: the CLIs on PATH and a `gh` login."""
    bad = [f"{t} not on PATH" for t in ("claude", "gh", "git") if not shutil.which(t)]
    if shutil.which("gh") and subprocess.run(["gh", "auth", "status"], capture_output=True).returncode != 0:
        bad.append("gh is not logged in (`gh auth login`)")
    return bad


def add(repo: str, since: str | None = None, book: str | None = None, backfill: bool = False,
        prompts: str = "auto", **settings: object) -> str:
    """Start watching `repo`: create its home, its settings overlay and its book (v0001).

    Args:
        repo: owner/name, readable by the `gh` login.
        since: date (YYYY-MM-DD) from which PRs are collected; default today. Their samples are learned
            only with `backfill` (default: only samples reviewed from now on).
        book: rulebook .jsonl to start from. Default: with the LMCache prompts, the book in use of this
            lmreview's own state (the LMCache team's rules); with any other prompts, no entries.
        prompts: "lmcache" (lmreview/prompts/, written for LMCache), "generic" (lmreview/prompts/generic/,
            for any project), or a directory with the three prompt files; "auto": lmcache for a repository
            of the LMCache organization, else generic. Other than lmcache, they are rendered into
            <home>/prompts/ and [project] names the repository in every prompt.
        **settings: any of DEFAULTS.
    """
    home = home_of(repo)
    if (home / "watch.json").exists():
        raise RuntimeError(f"{repo} is already watched ({home}); change settings with `lmreview watch set`")
    unknown = set(settings) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown watch settings: {sorted(unknown)}")
    owner, name = repo.split("/")
    if prompts == "auto":
        prompts = "lmcache" if owner.lower() == "lmcache" else "generic"
    src = None if prompts == "lmcache" else GENERIC if prompts == "generic" else pathlib.Path(prompts).resolve()
    if src and not all((src / f).exists() for f in PROMPT_FILES):
        raise FileNotFoundError(f"{src} must hold {', '.join(PROMPT_FILES)}")
    info = gh_graphql("query($o: String!, $n: String!) { repository(owner: $o, name: $n) "
                      "{ nameWithOwner description defaultBranchRef { name } viewerPermission } }",
                      o=owner, n=name)["repository"]
    branch = info["defaultBranchRef"]["name"]
    about = " ".join((info.get("description") or "").split()).rstrip(".")
    now = _now()
    since = since or now.date().isoformat()
    dt.date.fromisoformat(since)  # a bad date fails here, before anything is written
    home.mkdir(parents=True, exist_ok=True)
    if src:
        render_prompts(src, home / "prompts", name, about)
    (home / "config.toml").write_text(overlay(branch, since, (name, about) if src else None,
                                              home / "prompts" if src else None))
    note, seed = f"lmreview watch add {repo}", None
    if book is None and src is None:  # the LMCache prompts: start from the LMCache team's book in use
        from . import state
        n = state.head()
        if n:
            from .config import Config
            from .provenance import write_sources
            book = str(home / f"seed-{state.vname(n)}.jsonl")
            shutil.copy(state.book_path(state.vname(n)), book)
            # the comments behind the copied rules, so a review here can link a rule to where it was learned
            write_sources(state.load_book(state.vname(n)), Config().data / "dataset" / "comments.jsonl",
                          home / "state" / "sources.json")
            seed = f"{github.REPO_OWNER}/{github.REPO_NAME} {state.vname(n)}"  # this process's repository
            note += f"; seeded from {state.STATE} {state.vname(n)}"
    if book is None:
        book = str(home / "empty-book.jsonl")
        pathlib.Path(book).write_text("")
    code, out = lmreview(home, repo, ["book", "init", str(pathlib.Path(book).resolve()), "--note", note]
                         + (["--seeded-from", seed] if seed else []), "init")
    if code:
        raise RuntimeError(f"init failed:\n{out}")
    w = {"repo": info["nameWithOwner"], "branch": branch, "since": since, "prompts": prompts,
         "learn_from": since + "T00:00:00Z" if backfill else _iso(now), "added": _iso(now),
         "settings": {**DEFAULTS, **settings}, "reviewed": {}, "learned": {}, "spent": {"review": 0.0, "learn": 0.0},
         "cycles": 0, "last_cycle": None, "permission": info["viewerPermission"]}
    save(home, w)
    return (f"watching {w['repo']} (branch {branch}, prompts {prompts}) in {home}\n"
            + (f"prompts: {home / 'prompts'} (edit them for this project's conventions)\n" if src else "") + out.strip())


def set_(repo: str, **settings: object) -> str:
    """Change settings of a watched repository."""
    home = home_of(repo)
    w = load(home)
    unknown = set(settings) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown watch settings: {sorted(unknown)}")
    w["settings"].update(settings)
    save(home, w)
    return json.dumps(w["settings"], indent=1, sort_keys=True)


def open_prs(repo: str) -> list[dict]:
    """The open PRs of `repo`, most recently updated first."""
    owner, name = repo.split("/")
    out, after = [], None
    while True:
        d = gh_graphql(OPEN_Q, owner=owner, name=name, after=after)["repository"]["pullRequests"]
        out += [n for n in d["nodes"] if n]
        if not d["pageInfo"]["hasNextPage"]:
            return out
        after = d["pageInfo"]["endCursor"]


def is_bot(pr: dict) -> bool:
    a = pr.get("author") or {}
    return a.get("__typename") == "Bot" or (a.get("login") or "").endswith("[bot]")


def in_range(pr: dict, lo: str | None, hi: str | None) -> bool:
    """Whether `pr` was created in [lo, hi) (ISO UTC times; None: open-ended)."""
    return (not lo or pr["createdAt"] >= lo) and (not hi or pr["createdAt"] < hi)


def to_review(w: dict, prs: list[dict], again: bool = False) -> list[dict]:
    """The open PRs to review: no drafts (unless the "drafts" setting) or bots, and a head not reviewed yet
    (`again`: reviewed or not). Oldest created first. The range (created) is the caller's: pick_prs."""
    s, out = w["settings"], []
    for pr in prs:
        if (pr["isDraft"] and not s["drafts"]) or is_bot(pr):
            continue
        if again:
            out.append(pr)
            continue
        r = w["reviewed"].get(str(pr["number"])) or {}
        if r.get("handoff") and not (deep_of(s, pr) and not r.get("deep")):  # handed to people: only by the label
            continue
        if r.get("commit") == pr["headRefOid"] and (r.get("ok") or r.get("fails", 0) >= MAX_FAILS) \
                and (r.get("deep") or not deep_of(s, pr) or not r.get("ok")) \
                and not (r.get("ok") and r.get("pending") == "confirm"):  # labeled later / to confirm: again
            continue
        out.append(pr)
    return sorted(out, key=lambda p: p["createdAt"])


def _bound(t: str | None, end: bool = False) -> str | None:
    """A --from / --to value as an ISO time: a date YYYY-MM-DD is its start (--to: the next day's start)."""
    if not t:
        return None
    if len(t) == 10:
        d = dt.date.fromisoformat(t) + dt.timedelta(days=1 if end else 0)
        return d.isoformat() + "T00:00:00Z"
    t_ = _parse(t)
    return _iso((t_ if t_.tzinfo else t_.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc).replace(microsecond=0))


def pick_prs(w: dict, prs: list[dict], oldest: int | None = None, newest: int | None = None,
             lo: str | None = None, hi: str | None = None, again: bool = False) -> list[dict]:
    """The one selection both ways of reviewing use (a cycle: the "review_from"/"review_to" range and at most
    "max_reviews"; `watch review`: its own flags): the PRs to_review keeps, created in [lo, hi) (ISO UTC, from
    _bound), then the `oldest` or `newest` N by creation time; with neither N, all of them.

    Returns:
        the PRs, oldest created first.
    """
    sel = to_review(w, [p for p in prs if in_range(p, lo, hi)], again)
    if oldest:
        sel = sel[:oldest]
    elif newest:
        sel = sel[-newest:]
    return sel


def labels_of(pr: dict) -> set[str]:
    return {x.get("name") for x in ((pr.get("labels") or {}).get("nodes") or [])}


_ROLES: dict[tuple[str, str], tuple[float, str]] = {}


def role(repo: str, login: str) -> str:
    """`login`'s role on `repo` (admin | maintain | write | triage | read | none), cached for an hour."""
    k, now = (repo, login), time.time()
    if k not in _ROLES or now - _ROLES[k][0] > 3600:
        p = subprocess.run(["gh", "api", f"repos/{repo}/collaborators/{login}/permission", "-q", ".role_name"],
                           capture_output=True, text=True)
        _ROLES[k] = (now, p.stdout.strip() if p.returncode == 0 else "none")
    return _ROLES[k][1]


def maintainer(w: dict, login: str | None) -> bool:
    return bool(login) and role(w["repo"], login) in MAINTAINERS


def asks(w: dict, pr: dict) -> tuple[str | None, list[int], bool]:
    """What maintainers asked of `pr` since the repository was added: a `/lmreview review|deep` comment not
    handled yet, or the ASK_LABEL label added by one (an author asking for their own reviews would spend at will).

    Returns:
        (None | "review" | "deep", the ids of the comments asking, whether the label asks).
    """
    done = set((w["reviewed"].get(str(pr["number"])) or {}).get("asks_done") or [])
    kind, ids = None, []
    for c in ((pr.get("comments") or {}).get("nodes") or []):
        m = ASK_CMD.match(c.get("body") or "")
        if not m or c.get("databaseId") in done or (c.get("createdAt") or "") < w.get("added", "") \
                or not maintainer(w, (c.get("author") or {}).get("login")):
            continue
        ids.append(c["databaseId"])
        kind = "deep" if m[1] == "deep" or kind == "deep" else "review"
    by = [e for e in ((pr.get("timelineItems") or {}).get("nodes") or []) if (e.get("label") or {}).get("name") == ASK_LABEL]
    rec = w["reviewed"].get(str(pr["number"])) or {}
    label = ASK_LABEL in labels_of(pr) and bool(by) and (by[-1].get("createdAt") or "") > rec.get("label_done_at", "") \
        and maintainer(w, (by[-1].get("actor") or {}).get("login"))  # once per labeling, even if removing it fails
    return kind or ("review" if label else None), ids, label


def asked_prs(w: dict, prs: list[dict]) -> list[dict]:
    """The open PRs someone asked to review now (asks), oldest created first, each with "asked" set; drafts,
    handed-over PRs and reviewed heads included: a person asked."""
    out = []
    for pr in prs:
        kind, _, _ = asks(w, pr)
        if kind:
            out.append({**pr, "asked": kind})
    return sorted(out, key=lambda p: p["createdAt"])


def ack(w: dict, pr: dict, post: bool) -> None:
    """Mark the asks of `pr` handled (saved by the caller); with `post`, on GitHub too: an eyes reaction on
    each comment, the label removed."""
    _, ids, label = asks(w, pr)
    rec = w["reviewed"].setdefault(str(pr["number"]), {})
    rec["asks_done"] = (rec.get("asks_done") or [])[-50:] + ids
    if label:
        by = [e for e in pr["timelineItems"]["nodes"] if (e.get("label") or {}).get("name") == ASK_LABEL]
        rec["label_done_at"] = by[-1].get("createdAt") or _iso(_now())
    if not post:
        return
    for i in ids:
        ghreview.api("POST", f"repos/{w['repo']}/issues/comments/{i}/reactions", {"content": "eyes"})
    if label:
        ghreview.api("DELETE", f"repos/{w['repo']}/issues/{pr['number']}/labels/{ASK_LABEL}")


def head_time(pr: dict) -> str:
    """When the PR's head commit was committed (its committer date: a rebase or amend renews it), else when
    the PR was created."""
    c = ((pr.get("commits") or {}).get("nodes") or [{}])[-1].get("commit") or {}
    return c.get("committedDate") or pr["createdAt"]


def quiet(w: dict, pr: dict, now: dt.datetime | None = None) -> bool:
    """Whether `pr` has had no new commit for the settings' "quiet_minutes"."""
    m = float(w["settings"].get("quiet_minutes") or 0)
    return (now or _now()) - _parse(head_time(pr)) >= dt.timedelta(minutes=m)


def due(w: dict, prs: list[dict], now: dt.datetime | None = None) -> tuple[list[dict], list[dict], list[dict]]:
    """What a cycle reviews, in order: (asked by people, then the settings' range of PRs that are quiet; the
    PRs in range still waiting to be quiet)."""
    s = w["settings"]
    asked = asked_prs(w, prs)
    rest = [p for p in pick_prs(w, prs, lo=s["review_from"], hi=s["review_to"])
            if p["number"] not in {a["number"] for a in asked}]
    return asked, [p for p in rest if quiet(w, p, now)], [p for p in rest if not quiet(w, p, now)]


def backlog(w: dict, prs: list[dict], now: dt.datetime | None = None) -> str:
    """One line: the heads waiting for a review (asked by people, to confirm), the longest wait, and how long
    the cycles would take to clear them (from the recent cycles' pace)."""
    s = w["settings"]
    asked, auto, busy = due(w, prs, now)
    todo = asked + auto
    if not todo:
        return "backlog: none" + (f" ({len(busy)} waiting to be quiet)" if busy else "")
    conf = sum((w["reviewed"].get(str(p["number"])) or {}).get("pending") == "confirm" for p in auto)
    now = now or _now()
    def since(p: dict) -> dt.datetime:  # waiting for us: since the head, the repository's adding, or being quiet
        q = _parse(head_time(p)) + (dt.timedelta(minutes=float(s.get("quiet_minutes") or 0)) if not p.get("asked") else dt.timedelta())
        return max(q, _parse(p["createdAt"]), _parse(w.get("added") or p["createdAt"]))
    old = min(todo, key=since)
    wait = int((now - since(old)).total_seconds() // 60)
    starts = [_parse(x) for x in w.get("recent_cycles") or []]
    cycles = -(-len(todo) // max(1, int(s["max_reviews"])))
    eta = ""
    if len(starts) >= 2:
        per = (starts[-1] - starts[0]).total_seconds() / (len(starts) - 1)
        eta = f" ≈ {cycles * per / 60:.0f} min"
    return (f"backlog: {len(todo)} heads ({len(asked)} asked by people, {conf} to confirm); oldest waiting "
            f"{wait // 60}h{wait % 60:02d}m (#{old['number']}); at {s['max_reviews']}/cycle {cycles} cycle(s){eta}"
            + (f"; {len(busy)} more waiting to be quiet" if busy else ""))


def _range_note(s: dict) -> str:
    """The settings' range of PRs a cycle reviews, as text ("" when it is every PR)."""
    lo, hi = s.get("review_from"), s.get("review_to")
    return f", created {lo or 'any time'} to {hi or 'now and on'}" if lo or hi else ""


_W = threading.Lock()  # guards a home's watch.json record while its reviews run in parallel


def deep_of(s: dict, pr: dict) -> int:
    """How many main reviews `pr` gets at most: settings' "deep" when it carries the "deep_label" label and
    "deep" > 1, else 0 (a normal review)."""
    names = {x.get("name") for x in ((pr.get("labels") or {}).get("nodes") or [])}
    d = int(s.get("deep") or 0) if pr.get("asked") == "deep" or (s.get("deep_label") and s["deep_label"] in names) else 0
    return d if d > 1 else 0


def prior_record(home: pathlib.Path, w: dict, n: int, c: str) -> pathlib.Path | None:
    """The record of PR `n`'s last good review, which a review of `c` follows up (docs/followup-review.md);
    None for a first review. The same head when it is reviewed again (a confirmation, a deep review)."""
    r = w["reviewed"].get(str(n)) or {}
    f = r.get("file") if r.get("ok") else r.get("last_ok_file")
    p = pathlib.Path(f + ".json") if f else None
    return p if p and p.exists() else None


def patch_id(home: pathlib.Path, repo: str, n: int, head: str | None = None) -> str | None:
    """`git patch-id --stable` of PR `n`'s diff as GitHub computes it now (merge base to head): equal for two
    heads when a push only rebased the PR. None when it cannot be had, or when the PR's head is no longer
    `head` (a push since the listing: its diff is not that head's)."""
    if head:
        h = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{n}", "-q", ".head.sha"], capture_output=True, text=True)
        if h.returncode or h.stdout.strip() != head:
            return None
    d = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{n}", "-H", "Accept: application/vnd.github.diff"],
                       capture_output=True, text=True)
    if d.returncode or not d.stdout.strip():
        return None
    p = subprocess.run(["git", "patch-id", "--stable"], input=d.stdout, capture_output=True, text=True,
                       cwd=home if (home / "repo").exists() else None)
    return p.stdout.split()[0] if p.returncode == 0 and p.stdout.strip() else None


def review_one(home: pathlib.Path, w: dict, pr: dict, post: bool, skip_rebase: bool = True) -> str:
    """Review the head of `pr` (a deep review if it is labeled so, deep_of), as a follow-up of its last
    review if any, keep it in reviews/, post it if `post`, and hand the PR to people when the AI review is
    done (handoff.py); records the result in `w`. `skip_rebase`: a new head whose PR diff is the last
    reviewed one's (a rebase) is recorded as reviewed without a review."""
    n, c = pr["number"], pr["headRefOid"]
    prev = w["reviewed"].get(str(n)) or {}
    patch = patch_id(home, w["repo"], n, c)
    if skip_rebase and not pr.get("asked") and prev.get("ok") and prev.get("commit") != c and patch \
            and patch == prev.get("patch"):
        with _W:
            w["reviewed"][str(n)] = {**prev, "commit": c, "at": _iso(_now()), "rebased_from": prev["commit"]}
            save(home, w)
        if post:
            ghreview.set_status(w["repo"], c, "success", f"a rebase of {prev['commit'][:8]}, reviewed there",
                                prev.get("posted"))
        return f"#{n} {c[:8]}: the PR's diff is that of {prev['commit'][:8]} (a rebase): not reviewed again"
    deep = deep_of(w["settings"], pr)
    name = f"{n}-{c[:8]}" + ("-deep" if deep > 1 else "")
    out, k = home / "reviews" / name, 1
    while out.with_suffix(".json").exists():  # the same head again (a confirmation, --again): keep the earlier one
        k += 1
        out = home / "reviews" / f"{name}-{k}"
    last = home / "reviews" / (name if k == 2 else f"{name}-{k - 1}")
    recorded = {prev.get("file"), prev.get("last_ok_file"), prev.get("failed_file")}
    if k > 1 and str(last) not in recorded and (not prev.get("at")
                                                or last.with_suffix(".json").stat().st_mtime > _parse(prev["at"]).timestamp()):
        # finished after the last record, but the watcher stopped before recording it: record it, no new run
        with _W:
            return _record(home, w, pr, post, last, 0, "", deep, patch) + " (recorded late)"
    out.parent.mkdir(exist_ok=True)
    if post:
        ghreview.set_status(w["repo"], c, "pending", "deep review in progress" if deep > 1 else "review in progress")
    prior = prior_record(home, w, n, c)
    code, log = lmreview(home, w["repo"], ["review", str(n), "--commit", c, "--out", str(out)]
                         + (["--deep", str(deep)] if deep > 1 else [])
                         + (["--prior", str(prior)] if prior else []), f"review-{n}")
    with _W:  # parallel reviews: one records (and posts, which publishes the book once) at a time
        return _record(home, w, pr, post, out, code, log, deep, patch)


def _record(home: pathlib.Path, w: dict, pr: dict, post: bool, out: pathlib.Path, code: int, log: str,
            deep: int, patch: str | None = None) -> str:
    """review_one's second half: record a finished review in `w` (saved), post it if `post`, hand the PR
    over when it is done."""
    n, c = pr["number"], pr["headRefOid"]
    s = w["settings"]
    prev = w["reviewed"].get(str(n)) or {}
    fails = prev.get("fails", 0) if prev.get("commit") == c else 0
    keep = {k: prev[k] for k in ("rounds", "clean", "patch", "handoff", "asks_done", "label_done_at") if k in prev}
    rec = {**keep, "commit": c, "at": _iso(_now()), "ok": code == 0 and out.with_suffix(".json").exists(),
           **({"deep": deep} if deep > 1 else {})}
    if not rec["ok"]:
        # the last good review, which the next try still follows up (prior_record)
        last = prev.get("file") if prev.get("ok") else prev.get("last_ok_file")
        last_c = prev.get("commit") if prev.get("ok") else prev.get("last_ok_commit")
        rec.pop("deep", None)  # "deep" marks a deep review done; a failed one is tried again
        w["reviewed"][str(n)] = {**rec, **({"last_ok_file": last} if last else {}),
                                 **({"last_ok_commit": last_c} if last_c else {}),
                                 **({"pending": prev["pending"]} if prev.get("pending") else {}),
                                 "fails": fails + 1, "error": log.strip().splitlines()[-1:] or [""],
                                 "failed_file": str(out)}  # its .json may exist (a later step failed): not a review
        save(home, w)
        if post:
            ghreview.set_status(w["repo"], c, "pending" if fails + 1 < MAX_FAILS else "error",
                                f"review failed, will retry ({fails + 1}/{MAX_FAILS})" if fails + 1 < MAX_FAILS
                                else f"review failed {MAX_FAILS} times; push, or comment /lmreview review")
        return f"#{n} {c[:8]}: review FAILED ({fails + 1}/{MAX_FAILS}), see {home / 'logs'}"
    r = json.loads(out.with_suffix(".json").read_text())
    rec["file"] = str(out)
    if patch:
        rec["patch"] = patch
    rec["cost"] = float(r.get("cost") or 0)
    rec["findings"] = len(r.get("findings") or [])
    if r.get("followup"):
        rec["followup"] = r["followup"]["counts"]
    # the same head reviewed again (also after a failed try of it): not a round
    same = (prev.get("commit") if prev.get("ok") else prev.get("last_ok_commit")) == c
    st = handoff.decide(r, prev, same, int(s.get("max_rounds") or 0))
    rec.update(rounds=st["rounds"], clean=st["clean"])
    reopened = None
    new_, still_, _ = handoff.open_severe(r)
    if pr.get("asked") and (rec.get("handoff") or {}).get("decision") == "ready" and (new_ or still_):
        # a maintainer asked again and the review disagrees with "ready": back to the AI loop, label off
        reopened = rec.pop("handoff")
        if post:
            ghreview.api("DELETE", f"repos/{w['repo']}/issues/{n}/labels/{handoff.LABELS['ready']}")
    rec.pop("pending", None)
    if st["decision"] == "confirm" and not rec.get("handoff"):
        rec["pending"] = "confirm"
    w["spent"]["review"] += rec["cost"]
    line = f"#{n} {c[:8]}: {rec['findings']} findings, ${rec['cost']:.2f} -> {out}.md"
    if post:
        published = publish_book(home, w)  # before the review that links it
        if published:
            line += f"; {published}"
        rec["posted"], why = ghreview.post_review(w["repo"], n, out)
        line += f"; posted {rec['posted']}" if rec["posted"] else f"; post FAILED: {why}"
        if rec["posted"] and r.get("followup"):  # the earlier findings' threads: a reply where the status changed
            from .followup import post_thread_updates
            done = post_thread_updates(r)
            if done:
                line += f"; {len(done)} thread update(s)" + (" (some FAILED)" if any("FAILED" in x for x in done) else "")
    if st["decision"] in handoff.LABELS and not rec.get("handoff"):
        ho = {"decision": st["decision"], "at": rec["at"], "commit": c, "rounds": st["rounds"],
              **({"why": handoff.suspect(r) or "the injection check failed"} if st["decision"] == "suspect" else {})}
        if post:
            ho["done"] = handoff.post(w["repo"], n, st["decision"])
            ho["labeled"] = "FAILED" not in ho["done"]
        else:
            ho.update(done="not labeled (post is off)", labeled=False)
        rec["handoff"] = ho
        line += f"; handed to people ({st['decision']}): {ho['done']}"
    elif st["decision"] == "confirm" and not rec.get("handoff"):
        line += "; no blocker/major: one more review of this head to confirm"
    if reopened:
        line += "; asked review found blocker/major: no longer ready, back to the AI review loop"
    if post:
        ghreview.set_status(w["repo"], c, *status_of(r, rec), rec.get("posted"))
    w["reviewed"][str(n)] = rec
    save(home, w)
    return line


def status_of(r: dict, rec: dict) -> tuple[str, str]:
    """The commit status after review `r` recorded as `rec`: (state, description)."""
    ho = rec.get("handoff")
    if ho:
        return "success", ("AI review done: ready for human review" if ho["decision"] == "ready"
                           else f"AI review done: needs a human ({ho['decision']})")
    if rec.get("pending") == "confirm":
        return "pending", "no blocker/major; one more review to confirm"
    new, still, disputed = handoff.open_severe(r)
    k = len(new) + len(still)
    return "success", f"{k} blocker/major open" if k else "no blocker/major"


def review_many(home: pathlib.Path, w: dict, prs: list[dict], post: bool, dry_run: bool = False,
                skip_rebase: bool = True) -> list[str]:
    """Review `prs` all at once (one process each); a line per PR, in the order given."""
    if dry_run:
        return [f"would review #{p['number']} {p['headRefOid'][:8]} (created {p['createdAt'][:10]}) {p['title'][:70]}"
                + (" and post it" if post else "") for p in prs]
    if not prs:
        return []
    with ThreadPoolExecutor(len(prs)) as ex:
        return list(ex.map(lambda p: _guarded(home, w, p, post, skip_rebase), prs))


def _guarded(home: pathlib.Path, w: dict, pr: dict, post: bool, skip_rebase: bool) -> str:
    """review_one; an exception becomes its line instead of failing the cycle's other reviews."""
    try:
        return review_one(home, w, pr, post, skip_rebase)
    except Exception as e:  # noqa: BLE001
        return f"#{pr['number']} {pr['headRefOid'][:8]}: FAILED: {type(e).__name__}: {e}"


def review_now(repo: str, oldest: int | None = None, newest: int | None = None, created_from: str | None = None,
               created_to: str | None = None, prs: list[int] | None = None, again: bool = False,
               dry_run: bool = False) -> str:
    """Review a chosen set of `repo`'s open PRs now, all at once, posting by the "post" setting; nothing is
    learned. `prs`: these numbers; else pick_prs. Waits for a cycle of the background watcher in progress."""
    home = home_of(repo)
    with lock(home, wait=True):
        w = load(home)
        open_ = open_prs(w["repo"])
        if prs:
            want = set(prs)
            sel = to_review(w, [p for p in open_ if p["number"] in want], again)
            missing = want - {p["number"] for p in open_}
        else:
            sel = pick_prs(w, open_, oldest, newest, _bound(created_from), _bound(created_to, end=True), again)
            missing = set()
        head = (f"[{_iso(_now())}] {w['repo']}" + (" (dry run)" if dry_run else "")
                + f": {len(sel)} PR(s) selected" + (f"; not open: {sorted(missing)}" if missing else ""))
        lines = review_many(home, w, sel, w["settings"]["post"], dry_run, skip_rebase=not again)
    return "\n".join([head] + ["  " + x for x in lines])


def repost(repo: str, n: int) -> str:
    """Post the saved review of PR `n`'s current head again, rendered as the code renders it now (no new review run)."""
    home = home_of(repo)
    w = load(home)
    rec = w["reviewed"].get(str(n)) or {}
    if not rec.get("ok"):
        raise RuntimeError(f"#{n} has no saved review")
    out = pathlib.Path(rec["file"])
    published = publish_book(home, w)
    code = ("import json, pathlib, sys; from lmreview.reviewer import github_review; o = sys.argv[1]; "
            "r = json.load(open(o + '.json')); "
            "[pathlib.Path(o + s).write_text(json.dumps(github_review(r, i), indent=1)) "
            "for s, i in (('.ghreview.json', True), ('.ghreview-flat.json', False))]")
    p = subprocess.run([sys.executable, "-c", code, str(out)], env=env_for(home, w["repo"]), capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr.strip()[-500:])
    url, why = ghreview.post_review(w["repo"], n, out, again=True)
    if not url:
        raise RuntimeError(f"post failed: {why}")
    rec["posted"] = url
    save(home, w)
    return (f"{published}\n" if published else "") + f"#{n}: posted {url}"


def _jsonl(p: pathlib.Path) -> list[dict]:
    return [json.loads(l) for l in p.open() if l.strip()] if p.exists() else []


def to_learn(home: pathlib.Path, w: dict, now: dt.datetime | None = None) -> tuple[list[dict], dict[str, int]]:
    """Settled train samples from `learn_from` on that are not learned yet, oldest first.

    Returns:
        (samples, counts of the samples left out by reason).
    """
    now = now or _now()
    ds = home / "data" / "dataset"
    prs = {p["pr"]: p for p in _jsonl(ds / "prs.jsonl")}
    last = {}  # comment id -> time, to find a sample's latest human comment
    for c in _jsonl(ds / "comments.jsonl"):
        last[c["id"]] = c.get("created") or ""
    settle = dt.timedelta(hours=float(w["settings"]["settle_hours"]))
    out, skipped = [], {}

    def skip(why: str) -> None:
        skipped[why] = skipped.get(why, 0) + 1

    for s in _jsonl(ds / "samples.jsonl"):
        key = f"{s['pr']}:{s['commit'][:8]}"
        if key in w["learned"]:
            continue
        if s["split"] != "train" or s["time"] < w["learn_from"]:
            skip("before learn_from")
            continue
        if s.get("approval_only"):
            skip("approval only")
            continue
        pr = prs.get(s["pr"]) or {}
        latest = max((last.get(i) or s["time"] for i in s["gold_ids"]), default=s["time"])
        if pr.get("state") == "OPEN" and pr.get("head") == s["commit"] and now - _parse(latest) < settle:
            skip("not settled")
            continue
        out.append(s)
    return sorted(out, key=lambda s: s["time"]), skipped


ROUND_COST = ("--review-cost", "--judge-cost", "--confirm-cost", "--distill-cost", "--vet-cost")


def learn(home: pathlib.Path, w: dict, samples: list[dict]) -> str:
    """One `lmreview round` on `samples`; marks them learned when it finishes."""
    keys = [f"{s['pr']}:{s['commit'][:8]}" for s in samples]
    cost = w["settings"]["round_cost"]
    args = ["round", *keys] + ([x for k in ROUND_COST for x in (k, str(cost))] if cost is not None else [])
    code, out = lmreview(home, w["repo"], args, "round")
    m = re.findall(r"round total: \$([0-9.]+)", out)
    spent = float(m[-1]) if m else 0.0
    w["spent"]["learn"] += spent
    if code:
        return f"round on {' '.join(keys)} FAILED (exit {code}; ${spent:.2f}), see {home / 'logs'}"
    for k in keys:
        w["learned"][k] = {"at": _iso(_now()), "round_cost": spent}
    book = re.findall(r"book in use: (v\d{4})", out) or re.findall(r"book (v\d{4})", out)
    return f"learned {len(keys)} sample(s): {' '.join(keys)}; ${spent:.2f}" + (f"; book {book[-1]}" if book else "")


def cycle(home: pathlib.Path, dry_run: bool = False, now: dt.datetime | None = None) -> str:
    """One review + learn pass over the repository of `home`: the unreviewed heads of the PRs created in the
    settings' range, oldest first, at most "max_reviews" at once. `dry_run`: only list what would be done
    (sync still runs: it is free and changes only the local dataset). Choosing PRs by hand: review_now."""
    with lock(home):
        w = load(home)  # inside the lock: a `watch review` that just finished has saved its records
        s, repo, lines = w["settings"], w["repo"], []
        if s["review"]:
            prs = open_prs(repo)
            asked, auto, busy = due(w, prs, now)
            todo = asked + auto
            drafts = sum(p["isDraft"] for p in prs) if not s["drafts"] else 0
            lines.append(f"review: {len(prs)} open PRs ({drafts} drafts, {sum(map(is_bot, prs))} by bots: skipped), "
                         f"{len(todo)} with an unreviewed head" + (f" ({len(asked)} asked by people)" if asked else "")
                         + (f", {len(busy)} more waiting to be quiet {s['quiet_minutes']:g} min" if busy else "")
                         + _range_note(s) + (f", reviewing {min(len(todo), s['max_reviews'])} now" if todo else ""))
            now_ = todo[:s["max_reviews"]]
            if not dry_run:
                w.setdefault("recent_cycles", []).append(_iso(_now()))
                w["recent_cycles"] = w["recent_cycles"][-6:]
                for p in now_:
                    if p.get("asked"):
                        ack(w, p, s["post"])
                save(home, w)
            lines += ["  " + x for x in review_many(home, w, now_, s["post"], dry_run)]
            if s["post"] and not dry_run:
                lines += ["  " + x for x in relabel(w)]
        if s["learn"]:
            code, out = lmreview(home, repo, ["sync"], "sync")
            if code:
                lines.append(f"learn: sync FAILED (exit {code}), see {home / 'logs'}")
            else:
                lines.append(f"learn: {out.strip().splitlines()[-1] if out.strip() else 'synced'}")
                todo, skipped = to_learn(home, w, now)
                lines.append(f"  {len(todo)} settled sample(s) to learn"
                             + (f"; left out: {', '.join(f'{k} {v}' for k, v in sorted(skipped.items()))}" if skipped else ""))
                batch = todo[:s["max_learn"]]
                if batch and dry_run:
                    specs = " ".join(f"{x['pr']}:{x['commit'][:8]}" for x in batch)
                    lines.append(f"  would run: lmreview round {specs}")
                elif batch:
                    lines.append("  " + learn(home, w, batch))
        if not dry_run:
            w["cycles"] += 1
            w["last_cycle"] = _iso(_now())
            save(home, w)
    return f"[{_iso(_now())}] {repo}" + (" (dry run)" if dry_run else "") + "\n" + "\n".join(lines)


def relabel(w: dict) -> list[str]:
    """Label the PRs handed to people whose label is missing (it failed, or post was off then)."""
    out = []
    for n, r in w["reviewed"].items():
        ho = r.get("handoff")
        if ho and ho.get("labeled") is False:
            ho["done"] = handoff.post(w["repo"], int(n), ho["decision"])
            ho["labeled"] = "FAILED" not in ho["done"]
            out.append(f"#{n}: handoff {ho['decision']}: {ho['done']}")
    return out


def run(repos: list[str] | None = None, once: bool = False, interval: int = 600, dry_run: bool = False) -> None:
    """Cycle over `repos` (default: every watched one) every `interval` seconds; `once`: one cycle."""
    bad = preflight()
    if bad:
        raise RuntimeError("cannot watch: " + "; ".join(bad))
    while True:
        hs = [home_of(r) for r in repos] if repos else homes()
        if not hs:
            raise RuntimeError(f"nothing watched under {root()}: `lmreview watch add OWNER/NAME` first")
        for h in hs:
            try:
                print(cycle(h, dry_run), flush=True)
            except Exception as e:  # one repository failing does not stop the others
                print(f"[{_iso(_now())}] {h.name}: cycle FAILED: {e}", flush=True)
        if once or dry_run:
            return
        time.sleep(interval)


def _pidfile() -> pathlib.Path:
    return root() / "watch.pid"


def running() -> int | None:
    """The pid of the background watcher started by `start`, if it is still alive."""
    try:
        pid = int(_pidfile().read_text().split()[0])
        os.kill(pid, 0)
        return pid
    except (FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
        return None


def start(repos: list[str] | None = None, interval: int = 600) -> str:
    """Run `watch run` in the background, detached from the terminal (its own session: closing the
    terminal or the SSH connection does not stop it). Output goes to <root>/watch.log."""
    if pid := running():
        raise RuntimeError(f"a watcher is already running (pid {pid}); `lmreview watch stop` first")
    bad = preflight()
    if bad:
        raise RuntimeError("cannot watch: " + "; ".join(bad))
    root().mkdir(parents=True, exist_ok=True)
    log = root() / "watch.log"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_ROOT) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    with open(log, "a") as f:
        p = subprocess.Popen([sys.executable, "-u", "-m", "lmreview", "watch", "run", *(repos or []),
                              "--interval", str(interval)], stdout=f, stderr=subprocess.STDOUT,
                             stdin=subprocess.DEVNULL, env=env, start_new_session=True)
    _pidfile().write_text(f"{p.pid} {_iso(_now())} {' '.join(repos or ['(all)'])}\n")
    time.sleep(2)
    if p.poll() is not None:
        raise RuntimeError(f"the watcher exited at once (code {p.returncode}); see {log}")
    return f"watcher started (pid {p.pid}, every {interval}s); log: {log}; stop: lmreview watch stop"


def stop() -> str:
    """Stop the background watcher and what it is running (a review or round in progress is lost)."""
    pid = running()
    if pid is None:
        _pidfile().unlink(missing_ok=True)
        return "no watcher running"
    os.killpg(pid, signal.SIGTERM)  # its session: the watcher and the lmreview / claude processes under it
    for _ in range(20):
        if running() is None:
            break
        time.sleep(0.5)
    else:
        os.killpg(pid, signal.SIGKILL)
    _pidfile().unlink(missing_ok=True)
    return f"watcher {pid} stopped"


def status() -> str:
    """The background watcher, then one block per watched repository."""
    pid = running()
    out = [f"watcher: running (pid {pid}; {_pidfile().read_text().strip()}); log {root() / 'watch.log'}" if pid
           else "watcher: not running (`lmreview watch start`)"]
    for h in homes():
        w = load(h)
        head = h / "state" / "HEAD.json"
        v = f"v{json.loads(head.read_text())['version']:04d}" if head.exists() else "none"
        s = w["settings"]
        out.append(f"{w['repo']} ({h})\n  book {v}; {sum(1 for r in w['reviewed'].values() if r.get('commit'))} PRs reviewed, {len(w['learned'])} samples "
                   f"learned; spent review ${w['spent']['review']:.2f}, learn ${w['spent']['learn']:.2f}; "
                   f"{w['cycles']} cycles, last {w['last_cycle'] or 'never'}\n  review {s['review']} (post {s['post']}, "
                   f"drafts {s['drafts']}, at most {s['max_reviews']}/cycle"
                   + _range_note(s) + f"); learn {s['learn']} (from {w['learn_from']}, "
                   f"settle {s['settle_hours']}h, at most {s['max_learn']} samples/cycle, round cap "
                   f"{'default' if s['round_cost'] is None else '$' + str(s['round_cost'])})")
        if s["review"]:
            try:
                out.append("  " + backlog(w, open_prs(w["repo"])))
            except Exception as e:  # noqa: BLE001 (GitHub unreachable: the rest of the status still shows)
                out.append(f"  backlog: unknown ({type(e).__name__}: {str(e)[:100]})")
    return "\n".join(out + ([] if len(out) > 1 else [f"nothing watched under {root()}"]))
