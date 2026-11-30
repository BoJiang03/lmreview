"""The review process state on disk: one prompt, one rulebook in use, its versions, and the ledger.
The steps that change it (judge, distill, vet, compress, retain, prune, round) are in learn.py.

    runs     = review(samples, reviewer=current())                  # cached by reviewer name
    ledger   = judge(runs, human_comments)                          # which comments are still to learn
    cand     = distill(book, ledger.to_distill)                     # a candidate book, not used yet
    book'    = vet(book, cand)                                      # promote what works, record what failed

A sample is one commit of a PR that a human reviewed (`#pr@commit8`), and its human comments are the
ground truth. Layout (lmreview/state/, versioned in git):

    HEAD.json              {"version": N, "updated"}: the book in use is history/vNNNN.jsonl
    book.jsonl             a copy of the book in use (what readers open)
    history/vNNNN.jsonl    every version, never rewritten; vNNNN.meta.json: parent, date, how it was made
    candidate/             at most one distill result waiting for vet: book.jsonl (+ .meta.json, .md), meta.json
    ledger.jsonl           one row per human comment that entered the process (see LEDGER)
    prompts/p<sha8>.md     every reviewer prompt ever used, by content hash (runs name it)
    log.jsonl              one line per step: review / judge / distill / vet / promote / rollback

Configuration lives in git, edited by people: the prompts (lmreview/prompts/reviewer.md, rulecheck.md,
rulepick.md) and lmreview/config.toml (see config.py). Runs and scores stay in <data>/runs and
<data>/scores (not in git), under the reviewer name `p<sha8>+vNNNN@<effort>-rc`, so a new
prompt, book or review setting never mixes with old runs. Each version's meta records the settings
that made it.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import pathlib
import re
import shutil

from typing import Iterator

from .config import Config, get, PROMPTS, RULES, settings
from .annotate import TIERS, entry_severity, severities, tier
from .progress import note, step

STATE = pathlib.Path(os.environ.get("LMREVIEW_STATE") or get("paths", "state")
                     or pathlib.Path(__file__).resolve().parent / "state")
MAX_TRIES = max(get("tiers", "max_tries").values())  # the most distill attempts any point gets (see tier_limit)


def row_tier(r: dict, sev: dict[str, str]) -> str:
    """The severity tier of a ledger row; a point without a severity counts as minor."""
    return tier(sev.get(str(r["comment"]))) or "minor"


def tier_limit(key: str, r: dict, sev: dict[str, str]) -> int:
    """[tiers] `key` for row `r`'s tier."""
    return int(get("tiers", key)[row_tier(r, sev)])

LEDGER = """ledger.jsonl rows: {"comment" (a point key: the comment id, or "<comment id>:<k>" for point k
of a comment that makes several, see annotate.py), "pr", "commit", "status", "reviewer" (whose run judged it),
"tries": [{"book", "entries", "result", "why", "date"}], "resolved_by": {"book", "entry"}, "note"}; a miss
confirmed by a second run (confirm_misses) also has "hits" ("0/2": missed twice; "1/2": found in the second
run) and "flaky": true when found in some run, or "unconfirmed": true when the second run could not be made.
status: covered (the reviewer found it without help) | to_distill | resolved (a book entry makes the
reviewer find it, checked by vet) | not_rulable (distill, two calls agreed: context / not an
issue / declined by the team) | needs_human ([tiers] max_tries distill attempts failed, only the PR author
objected to it: contested, or the two attribution calls disagreed: unclear).
retain adds "retained" ({"reviewer", "hits", "date"}) to a row caught often enough, or "unretained" to a
minor / nit row past its retain requeues (vet adds it to a nit row a new book stops catching: [tiers] vet_tolerate). A row's severity is not stored: it is its point's annotation (annotate.severities), and its tier
(annotate.tier: major+ / minor / nit) is what status and retain report by."""
STATUSES = ("covered", "to_distill", "resolved", "not_rulable", "needs_human")
_VER = re.compile(r"v\d{4}")


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _meta(path: pathlib.Path) -> pathlib.Path:
    return path.with_name(path.stem + ".meta.json")


def _write(path: pathlib.Path, text: str) -> None:
    """Atomic write: a crash leaves the old file or the new one, never half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def _jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r) + "\n" for r in rows)


@contextlib.contextmanager
def lock() -> Iterator[None]:
    """Only one state-changing step at a time (judge, distill, vet, rollback)."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / ".lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"another lmreview step holds {STATE / '.lock'}") from None
        yield


def log(step: str, **kw: object) -> None:
    """Append one line to log.jsonl."""
    STATE.mkdir(parents=True, exist_ok=True)
    with open(STATE / "log.jsonl", "a") as f:
        f.write(json.dumps({"time": _now(), "step": step, **kw}) + "\n")


# ---- books --------------------------------------------------------------------------------------

def vname(n: int) -> str:
    """Version name: 3 -> v0003."""
    return f"v{n:04d}"


def book_path(name: str) -> pathlib.Path:
    """Where rulebook `name` lives: vNNNN in history, the candidate's name in candidate/, else rules/."""
    if _VER.fullmatch(name):
        return STATE / "history" / f"{name}.jsonl"
    c = STATE / "candidate" / "meta.json"
    if c.exists() and json.loads(c.read_text()).get("name") == name:
        return STATE / "candidate" / "book.jsonl"
    return RULES / f"{name}.jsonl"


def head() -> int:
    """Version number of the book in use (0: none yet)."""
    p = STATE / "HEAD.json"
    return json.loads(p.read_text())["version"] if p.exists() else 0


def load_book(name: str) -> list[dict]:
    """The entries of rulebook `name` (see book_path)."""
    return [json.loads(l) for l in book_path(name).open() if l.strip()]


def version_meta(n: int) -> dict:
    """history/vNNNN.meta.json of version `n` ({} if none)."""
    p = _meta(STATE / "history" / f"{vname(n)}.jsonl")
    return json.loads(p.read_text()) if p.exists() else {}


def book_markdown(rules: list[dict], name: str) -> str:
    """A readable view of a rulebook for people (book.jsonl stays the source): active entries by kind,
    each with when / expect / why, then one line per retired entry."""
    act = [r for r in rules if r.get("status", "active") == "active"]
    sev = severities(Config())
    words = sum(len(f"{r.get('when', '')} {r.get('expect', '')}".split()) for r in act)
    L = [f"# Rulebook {name}", "", f"{len(act)} active entries, {words} words (when + expect; the reviewer sees "
         "these, not why or examples). Generated from book.jsonl; do not edit.", ""]
    for kind in ("principle", "knowledge"):
        ks = sorted((r for r in act if r.get("kind", "principle") == kind), key=lambda r: r["id"])
        if ks:
            L += [f"## {kind.capitalize()} ({len(ks)})", ""]
        for r in ks:
            L += [f"### {r['id']}", "", f"**When** {r.get('when', '')}", "", f"**Expect** {r.get('expect', '')}", ""]
            if r.get("why"):
                L += [f"*Why (record only)*: {r['why']}", ""]
            L += [f"<sub>v{r.get('version', 1)} · {entry_severity(r, sev) or 'no'} severity · area {r.get('area') or 'overall'} · "
                  f"{len(r.get('evidence') or [])} comments from {r.get('n_prs', 0)} PRs</sub>", ""]
    ret = [r for r in rules if r.get("status") == "retired"]
    if ret:
        L += [f"## Retired ({len(ret)})", ""] + [f"- {r['id']}: {r.get('concern') or r.get('when', '')[:100]}"
                                                for r in sorted(ret, key=lambda r: r["id"])]
    return "\n".join(L) + "\n"


def new_version(rules: list[dict], parent: int | None, **meta: object) -> int:
    """Write `rules` as the next version and make it the book in use. Returns its number."""
    n = max([int(p.stem[1:]) for p in (STATE / "history").glob("v*.jsonl")] or [0]) + 1
    _write(STATE / "history" / f"{vname(n)}.jsonl", _jsonl(rules))
    made_with = {k: settings()[k] for k in ("review", "judge", "annotate", "distill", "vet")}
    _write(_meta(STATE / "history" / f"{vname(n)}.jsonl"), json.dumps({"version": n, "parent": parent, "date": _now(),
                                                                "settings": made_with, **meta}, indent=1) + "\n")
    _write(STATE / "book.jsonl", _jsonl(rules))
    _write(STATE / "book.md", book_markdown(rules, vname(n)))
    _write(STATE / "HEAD.json", json.dumps({"version": n, "updated": _now()}, indent=1) + "\n")
    log("promote", version=n, parent=parent, **{k: v for k, v in meta.items() if k in ("by", "from")})
    return n


def rollback(to: int) -> int:
    """Make version `to` the book in use again, as a new version (history is never rewritten)."""
    with lock():
        return new_version(load_book(vname(to)), head(), by="rollback", **{"from": vname(to)})


# ---- the reviewer ---------------------------------------------------------------------------------

def config() -> dict:
    """The [review] settings (config.toml): effort and the rule check's."""
    return dict(settings()["review"])


def suffix(book: bool = True) -> str:
    """The reviewer-name suffix after @<effort>: -rc with a book (no rule check without one)."""
    return "-rc" if book else ""


PARTS = ("rulecheck", "rulepick")  # the other agents' prompts, versioned with reviewer.md


def prompt_id(save: bool = False) -> str:
    """`p<sha8>` of lmreview/prompts/reviewer.md, rulecheck.md and rulepick.md together, so editing any of
    them gives the reviewer a new name. With `save` (before a run uses it), their texts are kept in
    state/prompts/ (<id>.md, <id>.rulecheck.md, <id>.rulepick.md, <id>.params.json) so old runs stay
    reproducible."""
    texts = {"": (PROMPTS / "reviewer.md").read_text(), **{k: (PROMPTS / f"{k}.md").read_text() for k in PARTS}}
    # the staging threshold and the rule check's effort change its verdicts, so they are part of the name too
    stage = f"\0stage={get('review', 'rulecheck_stage_words')}\0rce={get('review', 'rulecheck_effort')}"
    pid = "p" + hashlib.sha256(("\0".join(texts.values()) + stage).encode()).hexdigest()[:8]
    files = {(f"{pid}.{k}.md" if k else f"{pid}.md"): text for k, text in texts.items()}
    files[f"{pid}.params.json"] = json.dumps(_params(), sort_keys=True) + "\n"
    for name, text in files.items():
        p = STATE / "prompts" / name
        if save and not p.exists():
            try:
                _write(p, text)
            except OSError:  # an installed copy may be read-only; the current files are found by hash
                pass
    return pid


PARAMS = ("rulecheck_effort", "rulecheck_stage_words")  # [review] settings hashed into the prompt id


def _params() -> dict:
    """The current values of the [review] settings in PARAMS."""
    return {k: get("review", k) for k in PARAMS}


def prompt_params(version: str) -> dict:
    """The PARAMS values prompt version `version` was named with: kept in state/prompts/<id>.params.json
    when the id was saved; the current config for the current version before it is saved.

    Args:
        version: a prompt version (p<sha8>).

    Returns:
        {setting: value} for every name in PARAMS.
    """
    p = STATE / "prompts" / f"{version}.params.json"
    return {**_params(), **json.loads(p.read_text())} if p.exists() else _params()


def part_path(version: str, part: str) -> pathlib.Path:
    """The `part` prompt ("rulecheck" or "rulepick") of prompt version `version`: kept in state/prompts once
    saved; the current file for the current version."""
    p = STATE / "prompts" / f"{version}.{part}.md"
    if p.exists() or version == prompt_id():
        return p if p.exists() else PROMPTS / f"{part}.md"
    raise FileNotFoundError(f"prompt {version} has no {p.name} in {STATE / 'prompts'}")


def prompt_path(version: str) -> pathlib.Path:
    """The prompt file of prompt version `version` (p<sha8>): from state/prompts, else the current reviewer.md."""
    p = STATE / "prompts" / f"{version}.md"
    if p.exists():
        return p
    if version == prompt_id():
        return PROMPTS / "reviewer.md"
    raise FileNotFoundError(f"prompt {version} is neither in {STATE / 'prompts'} nor the current reviewer.md")


def reviewer(book: str | None = None) -> str:
    """The reviewer name of the current prompt and config with `book` (default: the book in use). Learning
    (round, judge, distill) reviews with it too: it learns from what production misses (2026-11-26)."""
    c = config()
    book = book or (vname(head()) if head() else None)
    return f"{prompt_id()}" + (f"+{book}" if book else "") + f"@{c['effort']}" + suffix(bool(book))


# ---- the ledger -------------------------------------------------------------------------------------

def ledger() -> dict[int, dict]:
    """The ledger rows by comment id (see LEDGER)."""
    p = STATE / "ledger.jsonl"
    return {r["comment"]: r for r in map(json.loads, p.open()) if r} if p.exists() else {}


def save_ledger(rows: dict[int, dict]) -> None:
    """Write the ledger, sorted by sample and comment."""
    _write(STATE / "ledger.jsonl", _jsonl(sorted(rows.values(), key=lambda r: (r["pr"], r["commit"], str(r["comment"])))))


def outcomes() -> dict[str, dict[str, list[str]]]:
    """Per entry: the judged findings of learning reviews that cited it, as "helpful" (judged valid) and
    "harmful" (refuted: the judge and a second opinion agree it is wrong). Keys are
    "<reviewer> <pr>@<commit8> <finding id>", so a run judged again is counted once."""
    p = STATE / "outcomes.json"
    return json.loads(p.read_text()) if p.exists() else {}


def record_outcomes(rv: str, judged: list) -> dict[str, int]:
    """Add the outcomes of the judged runs `judged` ([(run, score)]) of reviewer `rv` to outcomes()."""
    from .schema import cites
    from .score import refuted
    rec, n = outcomes(), {"helpful": 0, "harmful": 0}
    for run, sc in judged:
        verdict = {a["id"]: a for a in sc.get("ai") or []}
        for x in run.get("findings") or []:
            a = verdict.get(x["id"])
            kind = None if a is None else "harmful" if refuted(a) else "helpful" if a.get("valid") is True else None
            if not kind:
                continue  # unsure, or one call against it: not evidence either way
            key = f"{rv} {run['pr']}@{run['commit'][:8]} {x['id']}"
            for r in cites(x):
                ks = rec.setdefault(r, {"helpful": [], "harmful": []})[kind]
                if key not in ks:
                    ks.append(key)
                    n[kind] += 1
    _write(STATE / "outcomes.json", json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return n


def sample(r: dict) -> str:
    """The sample of a ledger row: #pr@commit8."""
    return f"#{r['pr']}@{r['commit'][:8]}"


def to_distill(rows: dict[int, dict] | None = None, prs: set[int] | None = None) -> list[dict]:
    """Ledger rows still to learn (only on `prs`, if given)."""
    rows = ledger() if rows is None else rows
    return [r for r in rows.values() if r["status"] == "to_distill" and (not prs or r["pr"] in prs)]


def distill_order(r: dict) -> tuple:
    """Sort key of to_distill rows: flaky misses (found in some run, see confirm_misses) after the ones
    missed in every run, then by sample and comment."""
    return bool(r.get("flaky")), r["pr"], r["commit"], str(r["comment"])


def tries_note(r: dict) -> str:
    """What earlier distill attempts made of this comment, for the next attempt."""
    def rc(t: dict) -> str:  # the rule check's own verdict on the tried entry, on this comment's sample
        return "".join(f"; the rule check said of {v['entry']}: applies={v.get('applies')}, "
                       f"violated={v.get('violated')}: {v.get('why')}" for v in t.get("rulecheck") or [])
    return " | ".join(f"attempt {i + 1} ({t['book']}, entries {t.get('entries') or 'none'}): {t['result']}"
                      + (f" ({t['why']}{rc(t)})" if t.get("why") else "") for i, t in enumerate(r.get("tries") or []))


def distill_prompt_id() -> str:
    """Short hash of the prompts that decide what is learned and how (attribute, write, consolidate):
    a parked comment is retried once they change."""
    from . import distill as d
    return hashlib.sha256("\0".join((d.ATTRIBUTE, d.WRITE, d.MERGE_WRITE, d.GENERAL, d.CONSOLIDATE)).encode()).hexdigest()[:8]


def status() -> str:
    """Book in use, candidate, ledger counts by status and by sample."""
    rows, n = ledger(), head()
    by = {s: [r for r in rows.values() if r["status"] == s] for s in STATUSES}
    samples: dict[str, set] = {}
    for r in rows.values():
        samples.setdefault(sample(r), set()).add(r["status"])
    open_ = {k for k, v in samples.items() if "to_distill" in v}
    solved = {k for k, v in samples.items() if "resolved" in v and not v & {"to_distill", "needs_human"}}
    c = STATE / "candidate" / "meta.json"
    cand = json.loads(c.read_text()) if c.exists() else None
    m = version_meta(n)
    L = [f"book in use: {vname(n)} ({len(load_book(vname(n)))} entries; {m.get('by', '')} {m.get('date', '')[:10]})"
         if n else "book in use: none", f"reviewer: {reviewer()}",
         f"candidate: {cand['name']} (attempt {cand.get('attempt')}, {len(cand.get('comments') or [])} comments), "
         f"run `lmreview book vet`" if cand else "candidate: none",
         f"ledger: {len(rows)} comments on {len(samples)} samples: "
         + ", ".join(f"{s} {len(by[s])}" for s in STATUSES),
         f"samples: {len(solved)} solved by the book, {len(open_)} with comments to distill"]
    sev = severities(Config())
    for t in TIERS + (None,):
        rs = [r for r in rows.values() if tier(sev.get(str(r["comment"]))) == t]
        if rs:
            L.append(f"  {t or 'no severity'}: {len(rs)}: " + ", ".join(f"{s} {k}" for s in STATUSES
                                                                      if (k := sum(r['status'] == s for r in rs)))
                     + f"; retained {sum(1 for r in rs if r.get('retained'))}")
    if n:
        L.append("size (active entries, words, comments explained; fewer words per comment = more general): "
                 + " | ".join(f"{vname(v)}: " + ", ".join(map(str, book_size(load_book(vname(v)))))
                              for v in range(max(1, n - 3), n + 1) if book_path(vname(v)).exists()))  # a seeded state starts above v0001
    return "\n".join(L)


def book_size(rules: list[dict]) -> tuple[int, int, int]:
    """(active entries, words of their when/expect/why, distinct evidence comments): a book that explains
    the same comments in fewer words generalizes better."""
    act = [r for r in rules if r.get("status", "active") == "active"]
    words = sum(len(str(r.get(k) or "").split()) for r in act for k in ("when", "expect", "why"))
    return len(act), words, len({e for r in act for e in r.get("evidence") or []})


# ---- candidate -----------------------------------------------------------------------------------

def candidate() -> dict | None:
    """candidate/meta.json ({"name", "parent", "comments", "created"}), or None."""
    c = STATE / "candidate" / "meta.json"
    return json.loads(c.read_text()) if c.exists() else None


def candidate_name() -> str:
    """Name of the next candidate: `v<next>c<k>`, k counting the attempts on this book."""
    n, p = head(), STATE / "log.jsonl"
    k = sum(1 for x in map(json.loads, p.open()) if x["step"] in ("distill", "compress") and x.get("parent") == n) \
        if p.exists() else 0
    return f"{vname(n + 1)}c{k + 1}"


def clear_candidate() -> None:
    """Remove candidate/."""
    shutil.rmtree(STATE / "candidate", ignore_errors=True)


def init(book: str, note: str = "", seeded_from: str | None = None) -> int:
    """Start the state as v0001 (only when there is no state yet) from rulebook `book`: a .jsonl path (an
    empty file starts from no entries), or a name under rules/. `seeded_from` says where the book came from
    when it is another repository's ("LMCache/LMCache v0036"); book_label shows it."""
    if head():
        raise RuntimeError(f"state already at {vname(head())}")
    p = pathlib.Path(book) if book.endswith(".jsonl") else RULES / f"{book}.jsonl"
    with lock():
        return new_version([json.loads(l) for l in p.open() if l.strip()], None, by="init", **{"from": str(p)},
                           note=note, **({"seeded_from": seeded_from} if seeded_from else {}))


def book_label(name: str | None) -> str:
    """Whose rulebook `name` is, for people: "<owner>/<repo> vNNNN". Each repository learns its own book
    and numbers its versions from v0001, so a version number alone does not say which book it is."""
    from .github import REPO_NAME, REPO_OWNER
    if not name:
        return "no rulebook"
    if not _VER.fullmatch(name):
        return name  # a rulebook under rules/ or a candidate
    return f"{REPO_OWNER}/{REPO_NAME} {name}"


def book_seed() -> str | None:
    """The other repository's book this state started from ("LMCache/LMCache v0036"), if any (init --seeded-from)."""
    first = min((int(p.stem[1:]) for p in (STATE / "history").glob("v*.jsonl")), default=None)
    return version_meta(first).get("seeded_from") if first else None


def discard() -> str:
    """Drop the candidate without vetting it (its comments stay to_distill, no attempt is counted)."""
    with lock():
        c = candidate()
        clear_candidate()
        if c:
            log("discard", name=c["name"])
        return f"discarded {c['name']}" if c else "no candidate"
