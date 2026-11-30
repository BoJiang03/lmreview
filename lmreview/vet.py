"""`lmreview book vet`: check a distill result (rulebook NEW built from BASE) before it becomes the next book.

distill only writes rules; vet decides whether they are kept. Three checks, then a verdict:

1. generality (free, no model): flags in the new or changed entries' text that tie a principle to the
   PR it came from: identifiers or numbers in "when"/"expect", "paths" naming single files.
2. effect: for every comment that NEW adds as evidence (the misses it was distilled from), the
   comment's sample is re-reviewed with BASE and with NEW. The entry works if NEW matches the comment
   with a finding citing it (or a linked principle/member). These runs leak (the entry was written
   from that comment): they show that the reviewer applies the rule, not that it generalizes. An
   existing entry that only gained evidence is replayed too: its comment was missed with that entry in
   the book, so only a run shows whether the miss was noise (resolved) or the entry does not fire on it.
3. side effects: the entries of BASE whose rendering or neighbours changed (a new parent principle,
   a revision, a new link; `--all`: every entry) are replayed on up to SIDE_PER_ENTRY of their own source
   comments (`--all`: every one). NEW runs first; a comment NEW still matches with a citation is kept.
   Only where NEW misses it does BASE run: matched under BASE but not under NEW is a regression. For a
   retired entry, NEW must still match the comment with some finding.
2b. revisions: a revised entry is re-reviewed on the samples whose invalid findings triggered the
   revision; a finding citing it that is judged invalid again means the revision did not fix it.

A replaced or trimmed entry replays the source comments it was proven to correct; its unproven source
comments are not replayed (BASE nearly always misses them too, so they decide nothing; the report counts
them). With no proven comment, every source comment is replayed. A case both
books missed gets one more run with BASE as well as NEW: a single BASE miss by noise would leave it
unprotected.

2, 2b and 3 share the runs: one review per sample with NEW, and with BASE only where needed. By default a
"review" here is the rule check alone (reviewer suffix -ro, see reviewer.ruleonly_of) with a judge that sees
only the comments the cases ask about: a rule change shows in the rule check, so the full review is not
replayed (about $0.8 per sample instead of $3.5). Runs are cached under data/runs/<reviewer>/,
so an earlier A/B with the same reviewer names costs nothing here. Single runs are noisy, so each
failing case gets one more run with NEW before it counts, and then a sequential check
decides every effect and side case from its counts over all runs on disk (runs.hits; repeats are
#r<k> runs): an effect case works at NEW 2/2, or at >= 3/4 where the first two disagree; a side case is
kept at NEW 1/1, 2/2 or >= 2/3, and LOST only when NEW misses it (0/2, or 1/3) and BASE matches it at
least once in two runs. Undecided cases (cost cap) make the vet INCOMPLETE.

Verdict, by what the next book takes: ALL KEPT if every entry with new evidence works on at least one
of its comments, nothing regressed and every revision fixed its trigger; PARTLY KEPT if some changes
fail (they are dropped or reverted, the rest promoted); NONE KEPT if none works; INCOMPLETE if any case
was not run (nothing is promoted). Generality flags are listed for the reader and keep nothing out.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import pathlib
import re
import threading
from types import SimpleNamespace

from . import runs
from .annotate import annotate, cid_of, norm, points, severities, tier
from .config import Config, get
from .parallel import capped_map
from .progress import note
from .reviewer import load_rules, parse_reviewer, reviewer_context, ruleonly_of, run_reviewer
from .runs import cached as is_cached, run_dir, run_models, save_run
from .schema import cites as finding_rules
from .score import hkey, load_gold, refuted, REPORTS, score_one
from .workspace import cached_pr, sample_workspace

SIDE_PER_ENTRY = int(get("vet", "side_per_entry"))  # side effects: source comments replayed per affected entry (`--all`: every one)
from .distill import book_meta, design_flags

LINKS = ("principle", "members")


def _related_ids(rules: list[dict]) -> dict[str, set[str]]:
    """Entry id -> ids linked to it by principle/members in either direction (itself included)."""
    m: dict[str, set[str]] = {r["id"]: {r["id"]} for r in rules}
    for r in rules:
        for x in ([r["principle"]] if r.get("principle") else []) + list(r.get("members") or []) \
                + list(r.get("replaces") or []):
            m.setdefault(r["id"], {r["id"]}).add(x)
            m.setdefault(x, {x}).add(r["id"])
    return m


def lint(r: dict) -> list[str]:
    """Generality flags for one entry (knowledge entries may name code; only their paths are checked)."""
    out = list(design_flags(r))  # OVERRIDE / PACKED: against how entries are written
    files = [p for p in r.get("paths") or [] if "*" not in p]
    if files:
        out.append(f"paths name single files: {files}")
    if r.get("kind") == "knowledge":
        return out
    text = f"{r.get('when', '')} {r.get('expect', '')}"
    ids = sorted(set(re.findall(r"`[^`]+`|\b[a-z]+_[a-z0-9_]+\b|\b\w+\(\)", text)))
    if ids:
        out.append(f"identifiers in when/expect: {ids[:5]}")
    nums = sorted(set(re.findall(r"(?<![\w.])\d+(?:\.\d+)?(?:[KMG]B?|%)?(?![\w.])", text)))
    if nums:
        out.append(f"numbers in when/expect: {nums[:5]}")
    return out


def effect_verdict(h: int, n: int) -> tuple[str, int]:
    """An effect case from NEW's counts (matched with a citation in h of n runs).

    Returns:
        ("works" | "no" | "more", runs wanted): works at n/n with n >= 2 or >= 3/4; no at 0/2, or when
        3/4 is out of reach; else "more" up to 2 runs, then 4.
    """
    if n < 2:
        return "more", 2 if n else 1
    if h == n:
        return "works", n
    if h == 0:
        return "no", n
    if n < 4:
        return ("no", n) if h + 4 - n < 3 else ("more", 4)
    return ("works" if 4 * h >= 3 * n else "no"), n


def side_verdict(h: int, n: int) -> tuple[str, int]:
    """A side case from NEW's counts.

    Returns:
        ("kept" | "miss" | "more", runs wanted): kept at 1/1, n/n or >= 2/3; miss at 0/2 or under 2/3
        after 3 runs; else "more" up to 2 runs (after a miss), then 3.
    """
    if n == 0:
        return "more", 1
    if h == n or (n >= 3 and 3 * h >= 2 * n):
        return "kept", n
    if h == 0 and n >= 2:
        return "miss", n
    if n < 3:
        return "more", n + 1 if h == 0 else 3
    return "miss", n


def base_verdict(h: int, n: int) -> tuple[str, int]:
    """BASE on a side case NEW misses: ("hit" at >= 1 match, "miss" at 0/2, else "more", runs wanted)."""
    return ("hit", n) if h else ("miss", n) if n >= 2 else ("more", 2)


def vet(book: str, base: str, prompt: str, effort: str, suffix: str, reps: int = 1,
        max_cost: float = 30.0, everything: bool = False, cfg: Config | None = None, out: dict | None = None,
        targets: set | None = None) -> str:
    """Vet rulebook `book` against `base`; see the module docstring.

    Args:
        book: the new rulebook (a distill result).
        base: the rulebook it was built from.
        prompt, effort, suffix: the reviewer is `<prompt>+<book>@<effort><suffix>`, and the same with base
            (learn.vet_step: the current prompt and effort, suffix -ro: the rule check alone).
        reps: runs per sample and book; a comment counts as matched if any run matches it.
        max_cost: cap for all runs together; 0 prints the plan only.
        everything: replay every active entry of base on its sources, not only the affected ones.
        cfg: configuration.
        targets: the comments the candidate was distilled for. Every entry that carries one of them as
            evidence is tested on it, even when the base already had that evidence (a revision made for it,
            or one an earlier vet promoted untested).
        out: filled with the structured result for state.vet: {"verdict", "J", "effect", "kept", "cost"}.

    Returns:
        The report, also written to reports/vet_<book>.md.
    """
    cfg = cfg or Config()
    p = _plan(book, base, prompt, effort, suffix, reps, everything, targets, cfg)
    L = _plan_lines(p, reps, max_cost, everything)
    if max_cost <= 0:
        return "\n".join(L + ["plan only (max-cost 0)"])
    for x in L[2:5]:
        note(x.lstrip("- "))
    r = _first_pass(p, reps, max_cost, cfg)
    _sequential(p, r, max_cost, cfg)
    _tolerate(r.J, cfg)
    return _report(p, r, L, out, cfg)


def _tolerate(J: dict, cfg: Config) -> None:
    """A side-effect loss of a point in a [tiers] vet_tolerate tier (nit) does not fail the change: it moves
    from J["lost"] to J["tolerated"], and learn.vet_step marks its ledger row "unretained"."""
    sev, ok = severities(cfg), set(get("tiers", "vet_tolerate"))
    J["tolerated"] = [(i, e) for i, e in J["lost"] if tier(sev.get(str(e))) in ok]
    J["lost"] = [x for x in J["lost"] if x not in J["tolerated"]]


def _plan(book: str, base: str, prompt: str, effort: str, suffix: str, reps: int, everything: bool,
          targets: set | None, cfg: Config) -> SimpleNamespace:
    """What to test: the changed entries, their effect cases (comments new to the book), the side-effect
    cases (source comments of affected base entries), revision fixes, and the runs that needs."""
    p = SimpleNamespace(book=book, base=base, prompt=prompt, effort=effort, suffix=suffix)
    p.meta = book_meta(book)
    act = lambda rs: {r["id"]: r for r in rs if r.get("status", "active") == "active"}  # noqa: E731
    p.new_rules, p.old_rules = new_rules, old_rules = load_rules(book), load_rules(base)
    p.N, p.O = N, O = act(new_rules), act(old_rules)
    ss, p.cm = load_gold(cfg)
    cm = p.cm
    where = {int(c): k for k, s in ss.items() for c in s["gold_ids"]}
    where |= {k: where[cid_of(k)] for k in cm if isinstance(k, str) and cid_of(k) in where}  # points
    p.tgt = tgt = lambda c: f"{where[c][0]}@{where[c][1][:8]}"  # noqa: E731
    p.w = w = f"{prompt}@{effort}"

    # what changed: new entries, changed text/scope, changed links, revisions, retirements
    p.touched = touched = {i for i, r in N.items() if i not in O or any(r.get(k) != O[i].get(k) for k in FIELDS + LINKS)}
    p.retired = retired = [i for i in O if i not in N]
    p.revised = revised = [i for i in O if i in N and N[i].get("version", 1) != O[i].get("version", 1)]
    p.rel = rel = _related_ids(new_rules)
    old_ev = {i: {norm(e) for e in r.get("evidence") or []} for i, r in O.items()}
    in_base = set().union(*old_ev.values()) if old_ev else set()
    tg = {norm(t) for t in targets or ()}
    effect = [(i, norm(e)) for i, r in N.items() for e in r.get("evidence") or []
              if norm(e) in where and (norm(e) not in in_base or norm(e) in tg)]  # comments new to the book (a parent's
    # inherited evidence is not new: its members' source comments are replayed as side effects)
    # one sample per PR: the one holding most of the new comments
    n_in: dict = {}
    for _, e in effect:
        n_in[where[e]] = n_in.get(where[e], 0) + 1
    def cached(k: tuple) -> int:  # runs already on disk for this sample (ties go to cached ones)
        return sum(any((cfg.data / "runs").glob(f"{prompt}+{b}@{effort}{suffix}*/{k[0]}-{k[1][:8]}*.json"))
                   for b in (base, book))
    best = {k[0]: max((x for x in n_in if x[0] == k[0]), key=lambda x: (n_in[x], cached(x))) for k in n_in}
    picked = {best[k[0]] for k in n_in}
    for i in dict.fromkeys(i for i, _ in effect):  # every entry needs one tested comment: add a sample
        if not any(where[e] in picked for j, e in effect if j == i):
            picked.add(max((where[e] for j, e in effect if j == i), key=lambda x: (n_in[x], cached(x))))
    p.effect = effect = [(i, e) for i, e in effect if where[e] in picked]
    eff_set = set(effect)
    p.affected = affected = [i for i in O if i not in N or everything or rel.get(i, {i}) & touched]
    # side effects: at most SIDE_PER_ENTRY source comments per entry (whether an entry still works shows
    # on any of them), preferring samples that are reviewed anyway or already have a run with NEW
    have = {tgt(e) for _, e in effect} | {t for i in revised for t in
                                         [x["target"] for x in (N[i].get("revised") or {}).get("signals") or []]}
    def has_new(t: str) -> bool:
        return any((cfg.data / "runs").glob(f"{prompt}+{book}@{effort}{suffix}*/{t.replace('@', '-')}*.json"))
    side, unproven = [], 0
    # a trimmed entry (rewritten shorter, same id) must keep everything it did, as a replaced one must
    full = set(retired) | {i for i in revised if (N[i].get("revised") or {}).get("reason") == "trim"}
    for i in affected:
        cs = [e for e in sorted(old_ev[i], key=str) if e in where and (i, e) not in eff_set]
        cs.sort(key=lambda e: (tgt(e) not in have, not has_new(tgt(e))))
        # a retired (replaced) entry: the comments it was proven to correct (its "corrected" tests), since
        # the replacement must keep what it did; with no such record, every source comment
        # (a test may be on another PR than the entry's sources: take every proven comment in the gold set)
        pr = [e for e in sorted(_proven(O[i]), key=str) if e in where and (i, e) not in eff_set] if i in full else []
        if pr and not everything:  # only the proven ones: an unproven source comment is nearly always missed by
            side += [(i, e) for e in pr]  # BASE too, so it decides nothing and costs runs (2026-11-25, v0030c1)
            unproven += sum(e not in set(pr) for e in cs)
        else:
            side += [(i, e) for e in (cs if everything or i in full else cs[:SIDE_PER_ENTRY])]
        have |= {tgt(e) for e in cs[:SIDE_PER_ENTRY]}
    p.side, p.unproven = side, unproven
    p.fixes = fixes = list(dict.fromkeys((i, x["target"]) for i in revised
                                         for x in (N[i].get("revised") or {}).get("signals") or []))
    p.cases = cases = ([(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in effect + side]
                       + [(i, {"target": t, "with": w, "comments": []}) for i, t in fixes])
    p.samples = samples = {t["target"] for _, t in cases}
    # rule-only replays check only the rules this change is about: the changed and retired entries, the
    # entries the cases test, and everything linked to those in either book (principle / members / replaces)
    only = None
    ruleonly = suffix.startswith("-ro")  # -ro or -ro-sh
    rel_old = _related_ids(old_rules)
    if ruleonly:
        only = set(touched) | set(retired) | {i for i, _ in cases}
        only |= {x for i in list(only) for x in rel.get(i, {i}) | rel_old.get(i, {i})}
    p.only = only

    def run_dir(b: str, k: int) -> pathlib.Path:
        return runs.run_dir(cfg, f"{prompt}+{b}@{effort}{suffix}" + run_tag(only), k)
    p.run_dir = run_dir
    p.todo = todo = [(book, t, k) for t in samples for k in range(1, reps + 1)
                     if not any(run_dir(book, k).glob(f"{t.split('@')[0]}-{t.split('@')[1]}*.json"))]
    per_run = EST_RO if ruleonly else EST_RUN * (2 if suffix else 1)
    # the sequential check runs NEW a second time on every effect sample (more only where the runs disagree)
    p.second = second = sorted({tgt(e) for _, e in effect} - {t for t in samples if any(
        run_dir(book, 2).glob(f"{t.split('@')[0]}-{t.split('@')[1]}*.json"))})
    p.est = (len(todo) + len(second)) * per_run  # base runs: only where NEW misses a side case
    p.flags = {i: f for i in sorted(touched) if (f := lint(N[i]))}
    return p


def _plan_lines(p: SimpleNamespace, reps: int, max_cost: float, everything: bool) -> list[str]:
    """The report's head: what is tested and what it costs, and the generality flags."""
    L = [f"# Vet of {p.book} (from {p.base})", "",
         f"- reviewer: {p.prompt}+<book>@{p.effort}{p.suffix}, {reps} run(s) per sample and book"
         + "; failures get one more run",
         f"- changed entries: {len(p.touched)} (revised {len(p.revised)}, retired {len(p.retired)}); "
         f"evidence comments added: {len(p.effect)}; base entries replayed for side effects: {len(p.affected)} "
         f"({len(p.side)} comments{', all entries' if everything else ''}; {p.unproven} unproven source comments not "
         f"replayed); revision fixes to check: {len(p.fixes)}",
         f"- {len(p.samples)} samples with the new book ({len(p.todo)} not cached yet"
         + (f", plus {len(p.second)} second runs of effect samples" if p.second else "")
         + f", est ${p.est:.0f}; the old book only where the new one misses a side-effect comment; more runs where "
         f"runs disagree), cap ${max_cost:.0f}", "",
         "## 1. Generality flags", ""]
    L += [f"- {i}: {'; '.join(f)}" for i, f in p.flags.items()] or ["- none"]
    L.append("")
    return L


def _key(r: dict) -> tuple:
    return (r["entry"], r["target"], tuple(r["comments"]))


def _classify(p: SimpleNamespace, Nw: dict, B: dict) -> dict:
    """Classify every case from the runs of the old book (B) and the new one (Nw)."""
    ck = lambda i, e: (i, p.tgt(e), (e,))  # noqa: E731
    fk = lambda i, t: (i, t, ())  # noqa: E731
    works, unknown = set(), set()
    for i, e in p.effect:
        n = Nw.get(ck(i, e), {})
        if n.get("passed") is None:
            unknown.add(i)
        if n.get("passed"):
            works.add(i)
    lost, kept, both_miss, s_unknown, s_which = [], 0, 0, 0, []
    for i, e in p.side:
        b, n = B.get(ck(i, e), {}), Nw.get(ck(i, e), {})
        nb = n.get("any") if i in p.retired else n.get("passed")  # a retired entry: caught by anything
        if nb:  # the new book still catches it: nothing lost, whatever the old book does
            kept += 1
        elif b.get("passed") is None or nb is None:
            s_unknown += 1
            s_which.append((i, e, "new" if nb is None else "base"))
        elif b["passed"] and not nb:
            lost.append((i, e))
        elif b["passed"]:
            kept += 1
        else:
            both_miss += 1
    not_fixed = [(i, t) for i, t in p.fixes if (Nw.get(fk(i, t), {}).get("invalid") or 0) > 0]
    f_unknown = [(i, t) for i, t in p.fixes if Nw.get(fk(i, t), {}).get("invalid") is None]
    no_effect = sorted({i for i, _ in p.effect} - works - unknown)
    return {"works": works, "unknown": unknown, "no_effect": no_effect, "lost": lost, "kept": kept,
            "both_miss": both_miss, "s_unknown": s_unknown, "s_which": s_which, "not_fixed": not_fixed, "f_unknown": f_unknown}


def _first_pass(p: SimpleNamespace, reps: int, max_cost: float, cfg: Config) -> SimpleNamespace:
    """Review the cases with the new book, the old book where needed, and once more where a case fails."""
    book, base, suffix, only, tgt, w = p.book, p.base, p.suffix, p.only, p.tgt, p.w
    note(f"[1/3] review {len(p.samples)} samples with the new book {book}")
    rows_n, c_n = replay_cases(book, p.cases, reps, max_cost, cfg, suffix=suffix, only=only)
    Nw = {_key(r): r for r in rows_n}
    # the old book: where the new one missed a side-effect comment (lost, or missed by both?), and
    # effect cases whose old run is cached anyway (for the report)
    def cached_old(t: str) -> bool:
        return any(p.run_dir(base, 1).glob(f"{t.replace('@', '-')}*.json"))
    need_b = ([(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in p.side
               if Nw.get((i, tgt(e), (e,)), {}).get("any" if i in p.retired else "passed") is False]
              + [(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in p.effect if cached_old(tgt(e))])
    note(f"[2/3] review {len({t['target'] for _, t in need_b})} samples with the old book {base} "
         f"(${c_n:.2f} so far)")
    rows_b, c_b = replay_cases(base, need_b, reps, max(0.0, max_cost - c_n), cfg, suffix=suffix, only=only) if need_b else ([], 0.0)
    B = {_key(r): r for r in rows_b}
    ck = lambda i, e: (i, tgt(e), (e,))  # noqa: E731

    J, c_r = _classify(p, Nw, B), 0.0
    note(f"      first pass: works {sorted(J['works'])}, not working {J['no_effect']}, lost {len(J['lost'])}, "
         f"revisions not fixed {len(J['not_fixed'])}")
    # single runs are noisy: a failing case gets one more run with NEW before it counts
    # a case both books missed gets one more run with BASE too: a BASE miss by noise would leave it unprotected
    both = [(i, e) for i, e in p.side if B.get(ck(i, e), {}).get("passed") is False
            and (Nw.get(ck(i, e), {}).get("any" if i in p.retired else "passed") is False)]
    again = ([(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in p.effect if i in J["no_effect"]]
             + [(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in J["lost"] + both]
             + [(i, {"target": t, "with": w, "comments": []}) for i, t in J["not_fixed"]])
    if both:
        note(f"[3/3] {len(both)} case(s) missed by both get one more run with {base}")
        rows_rb, c_rb = replay_cases(base, [(i, {"target": tgt(e), "with": w, "comments": [e]}) for i, e in both],
                               reps + 1, max(0.0, max_cost - c_b - c_n), cfg, suffix=suffix, only=only)
        B |= {_key(r): r for r in rows_rb if r["passed"] is not None}
        c_b += c_rb
    if again:
        note(f"[3/3] {len(again)} failing case(s) get one more run with {book} (${c_b + c_n:.2f} so far)")
        rows_r, c_r = replay_cases(book, again, reps + 1, max(0.0, max_cost - c_b - c_n), cfg, suffix=suffix, only=only)
        Nw |= {_key(r): r for r in rows_r if r["passed"] is not None}
        J = _classify(p, Nw, B)
    return SimpleNamespace(Nw=Nw, B=B, J=J, c_n=c_n, c_b=c_b, c_r=c_r, c_s=0.0, counts={})


def _sequential(p: SimpleNamespace, r: SimpleNamespace, max_cost: float, cfg: Config) -> None:
    """Decide every effect and side case from its counts over all runs on disk, running more where the
    runs disagree; updates r.J, r.counts and r.c_s."""
    book, base, effort, suffix, only, tgt, w = p.book, p.base, p.effort, p.suffix, p.only, p.tgt, p.w
    effect, side, retired, J, counts = p.effect, p.side, p.retired, r.J, r.counts
    rv_of = lambda b: f"{p.prompt}+{b}@{effort}{suffix}" + run_tag(only)  # noqa: E731
    by_new, by_old = {x["id"]: x for x in p.new_rules}, {x["id"]: x for x in p.old_rules}

    def cnt(b: str, i: str, e) -> tuple[int, int]:
        cites = None if b == book and i in retired else cite_ids(by_new if b == book else by_old, i)
        counts[(b, i, e)] = runs.hits(rv_of(b), tgt(e), e, cfg, cites)
        return counts[(b, i, e)]

    def decide() -> tuple[dict, dict]:
        """Verdicts of the effect and side cases, and the runs still wanted: {(book, k): [case]}."""
        v, want = {}, {}
        for i, e in effect:
            v[("e", i, e)] = x = effect_verdict(*cnt(book, i, e))
            if x[0] == "more":
                want.setdefault((book, x[1]), []).append((i, {"target": tgt(e), "with": w, "comments": [e]}))
        for i, e in side:
            v[("s", i, e)] = x = side_verdict(*cnt(book, i, e))
            if x[0] == "more":
                want.setdefault((book, x[1]), []).append((i, {"target": tgt(e), "with": w, "comments": [e]}))
            elif x[0] == "miss":
                v[("b", i, e)] = y = base_verdict(*cnt(base, i, e))
                if y[0] == "more":
                    want.setdefault((base, y[1]), []).append((i, {"target": tgt(e), "with": w, "comments": [e]}))
        return v, want

    c_b, c_n, c_r, c_s = r.c_b, r.c_n, r.c_r, 0.0
    V, want = decide()
    for _ in range(4):  # effect runs go 1 -> 2 -> 4, side NEW 1 -> 2 -> 3, BASE 1 -> 2
        left = max_cost - c_b - c_n - c_r - c_s
        if not want or left <= 0:
            break
        note(f"[seq] {sum(map(len, want.values()))} case(s) need more runs: "
             + ", ".join(f"{b} to {k} runs: {len(cs)}" for (b, k), cs in sorted(want.items())))
        for (b, k), cs in sorted(want.items()):
            _, c = replay_cases(b, cs, k, max(0.0, max_cost - c_b - c_n - c_r - c_s), cfg, suffix=suffix, only=only)
            c_s += c
        before = dict(counts)
        V, want = decide()
        if counts == before:  # nothing new could run (cost cap): the rest stays undecided
            break
    r.c_s = c_s
    works = {i for i, e in effect if V[("e", i, e)][0] == "works"}
    unknown = {i for i, e in effect if V[("e", i, e)][0] == "more"}
    lost, kept, both_miss, s_which = [], 0, 0, []
    for i, e in side:
        x, y = V[("s", i, e)][0], V.get(("b", i, e), ("", 0))[0]
        if x == "kept":
            kept += 1
        elif x == "more" or y == "more":
            s_which.append((i, e, "new" if x == "more" else "base"))
        elif y == "hit":
            lost.append((i, e))
        else:
            both_miss += 1
    J.update(works=works, unknown=unknown, no_effect=sorted({i for i, _ in effect} - works - unknown),
             lost=lost, kept=kept, both_miss=both_miss, s_unknown=len(s_which), s_which=s_which)
    note(f"      sequential check (${c_s:.2f}): works {sorted(works)}, not working {J['no_effect']}, "
         f"lost {len(lost)}, kept {kept}, undecided {len(unknown) + len(s_which)}")


def _report(p: SimpleNamespace, r: SimpleNamespace, L: list[str], out: dict | None, cfg: Config) -> str:
    """The verdict, the tests the kept entries gain, and the report (written to reports/vet_<book>.md)."""
    book, base, prompt, effort, suffix, tgt, w = p.book, p.base, p.prompt, p.effort, p.suffix, p.tgt, p.w
    effect, side, retired, fixes, O, cm = p.effect, p.side, p.retired, p.fixes, p.O, p.cm
    Nw, B, J, counts = r.Nw, r.B, r.J, r.counts
    c_b, c_n, c_r, c_s = r.c_b, r.c_n, r.c_r, r.c_s
    ck = lambda i, e: (i, tgt(e), (e,))  # noqa: E731
    fk = lambda i, t: (i, t, ())  # noqa: E731

    def mark(x: bool | None) -> str:
        return {True: "hit", False: "miss", None: "not run"}[x]

    eff_lines, fair = [], 0
    passed = lambda i, e: {"works": True, "no": False}.get(effect_verdict(*counts[(book, i, e)])[0])  # noqa: E731
    for i, e in effect:
        b, n = B.get(ck(i, e), {}), Nw.get(ck(i, e), {})
        nc, ba = passed(i, e), b.get("any")
        res = ("undecided" if nc is None else "corrected" if nc and ba is False
               else "both hit" if nc and ba else "fires, base not run" if nc
               else "new finds it, no citation" if n.get("any") else "miss")
        res += f" (NEW {counts[(book, i, e)][0]}/{counts[(book, i, e)][1]})"
        is_fair = i in O and bool(b.get("passed"))  # entry existed in base: a base hit citing it is fair
        fair += is_fair
        rh, rn = runs.hits(p.meta["runs"], tgt(e), e, cfg) if ba is None and p.meta.get("runs") else (0, 0)
        eff_lines.append(f"- {i} #{tgt(e)} c{e} ({cm[e]['author']}): {res}; base "
                         + (f"not run (the round's reviewer {rh}/{rn})" if ba is None and rn else mark(ba))
                         + (" (base cites it: fair hit)" if is_fair else ""))
    today = dt.date.today().isoformat()
    tests: dict[str, list[dict]] = {}
    for i, e in effect:  # an effect comment was missed by the round's review: that miss is the control
        b = B.get(ck(i, e), {})
        if passed(i, e):
            tests.setdefault(i, []).append(
                {"target": tgt(e), "control": f"{w}{suffix} on {base}" if b.get("any") is not None else "round miss",
                 "with": f"{prompt}+{book}@{effort}{suffix}", "result": "both-hit" if b.get("any") else "corrected",
                 "comments": [e], "date": today, "note": "vet effect"})
    reverted = ({i for i, _ in J["lost"]} | {i for i, _ in J["not_fixed"]}
                | {i for i in J["no_effect"] if i in O})  # back to the base text: untested
    tests = {i: ts for i, ts in tests.items() if i not in reverted}
    fails = J["no_effect"] or J["lost"] or J["not_fixed"]
    # anything left untested (cost cap, a failed run) makes the whole vet INCOMPLETE, even when some entries
    # already failed: promoting then would keep untested entries and skip their side-effect replays
    # otherwise the verdict says what the next book takes: every change, some (the failing ones are dropped
    # or reverted, the rest promoted), or none. A partial result is the normal outcome, not a failure.
    bad = sorted(set(J["no_effect"]) | {i for i, _ in J["lost"]} | {i for i, _ in J["not_fixed"]})
    verdict = ("INCOMPLETE" if J["unknown"] or J["s_unknown"] or J["f_unknown"] else
               "ALL KEPT" if not fails else "PARTLY KEPT" if J["works"] else "NONE KEPT")
    n_eff = len({i for i, _ in effect})
    L += ["## 2. Effect (leaky: rules on their own source comments)", "",
          f"entries working: {len(J['works'])}/{n_eff}; not working: {J['no_effect'] or 'none'}"
          + (f"; fair hits (existing entry on a new PR): {fair}" if fair else ""), ""] + eff_lines + [""]
    if fixes:
        L += ["## 2b. Revisions: the invalid findings that triggered them", ""]
        L += [f"- {i} #{t}: base {B.get(fk(i, t), {}).get('invalid')} invalid citing finding(s), "
              f"new {Nw.get(fk(i, t), {}).get('invalid')}" for i, t in fixes] + [""]
    L += ["## 3. Side effects", "", f"kept {J['kept']}, lost {len(J['lost'])}, lost but tolerated (tier) "
          f"{len(J.get('tolerated') or [])}, missed by both {J['both_miss']}, "
          f"not run {J['s_unknown']}"]
    def nb(i: str, e) -> str:
        """NEW and BASE counts of a side case, when the sequential check ran."""
        x, y = counts.get((book, i, e)), counts.get((base, i, e))
        return (f"NEW {x[0]}/{x[1]}" + (f", BASE {y[0]}/{y[1]}" if y else "") + "; ") if x else ""
    L += [f"- LOST {i}{' (retired)' if i in retired else ''} #{tgt(e)} c{e} ({nb(i, e)}{cm[e]['author']}: "
          f"{cm[e]['body'][:100]!r})" for i, e in J["lost"]]
    L += [f"- TOLERATED {i} #{tgt(e)} c{e} ({nb(i, e)}{cm[e]['author']}: {cm[e]['body'][:100]!r})"
          for i, e in J.get("tolerated") or []]
    L += [f"- NOT RUN ({side}) {i} #{tgt(e)} c{e}" + (f" ({nb(i, e).rstrip('; ')})" if nb(i, e) else "")
          for i, e, side in J.get("s_which") or []]
    L += [f"- kept after disagreeing runs: {i} #{tgt(e)} c{e} ({nb(i, e).rstrip('; ')})" for i, e in side
          if (x := counts.get((book, i, e))) and 0 < x[0] < x[1] and side_verdict(*x)[0] == "kept"]
    if out is not None:
        out.update(verdict=verdict, J=J, effect=effect, rows=list(Nw.values()), kept=_with_tests(_passing(p.new_rules, p.old_rules, O, J, p.rel), tests),
                   cost=c_b + c_n + c_r + c_s, retired=retired)
    unk = sum(runs.unknown_model(cfg, f"{prompt}+{b}@{effort}{suffix}" + run_tag(p.only), sorted(p.samples)) for b in (book, base))
    L = L[:2] + [f"**{verdict}** · cost ${c_b + c_n + c_r + c_s:.2f}", ""] \
        + ([f"- {unk} run(s) of unknown model (made before runs recorded their model)", ""] if unk else []) + L[2:]
    note(f"{verdict}: entries working {len(J['works'])}/{n_eff}, lost {len(J['lost'])} "
         f"(+{len(J.get('tolerated') or [])} tolerated), "
         f"revisions not fixed {len(J['not_fixed'])}" + (f"; dropped or reverted: {', '.join(bad)}" if bad else "")
         + f"; ${c_b + c_n + c_r + c_s:.2f}; report reports/vet_{book}.md",
         {"ALL KEPT": "ok", "PARTLY KEPT": "ok", "NONE KEPT": "err"}.get(verdict, "warn"))
    (REPORTS / f"vet_{book}.md").write_text("\n".join(L) + "\n")
    return "\n".join(L)

def _proven(r: dict) -> set:
    """The comments entry `r` was shown to correct: its "corrected" tests (vet effect or an A/B)."""
    return {norm(c) for t in r.get("tests") or [] if t.get("result") == "corrected" for c in t.get("comments") or []}


def _with_tests(rules: list[dict], tests: dict[str, list[dict]]) -> list[dict]:
    """`rules` with vet's effect records appended to each entry's "tests" (one per target and comments)."""
    out = []
    for r in rules:
        old = r.get("tests") or []
        have = {(t.get("target"), tuple(t.get("comments") or [])) for t in old}
        add = [t for t in tests.get(r["id"], []) if (t["target"], tuple(t["comments"])) not in have]
        out.append({**r, "tests": old + add} if add else r)
    return out


def _passing(new_rules: list[dict], old_rules: list[dict], O: dict, J: dict, rel: dict) -> list[dict]:
    """NEW without the changes vet failed: new entries that never worked are dropped; entries that lost
    a source hit or whose revision did not fix its trigger go back to their base version, and new
    entries linked to a lost entry are dropped with it (vet cannot tell which link caused the loss).
    A dropped replacement restores every entry it replaced. An existing entry that did not fire on a
    comment added to it also goes back to its base version: the comment leaves its evidence (it returns
    to the ledger to be tried again, where it counts as new evidence), and so does any revision made
    in the same change."""
    old_all = {r["id"]: r for r in old_rules}
    lost = {i for i, _ in J["lost"]} | {i for i, _ in J["not_fixed"]}
    back = {i for i in J["no_effect"] if i in O}  # reverted alone: its links did not cause the miss
    drop = {i for i in J["no_effect"] if i not in O}
    drop |= {x for i in lost for x in rel.get(i, set()) if x not in old_all}
    # a regroup (n -> m) is kept or undone whole: one dropped entry drops the others of its group
    gids = {r["regroup"] for r in new_rules if r["id"] in drop and r.get("regroup")}
    drop |= {r["id"] for r in new_rules if r.get("regroup") in gids and r["id"] not in old_all}
    # a dropped replacement gives back every entry it replaced, not only the one that lost a comment
    lost |= {r["id"] for r in new_rules if (r.get("retired") or {}).get("replaced_by") in drop
             or ((r.get("retired") or {}).get("regroup") in gids and r["id"] in old_all)}
    out = []
    for r in new_rules:
        if r["id"] in drop:
            continue
        r = dict(old_all[r["id"]]) if r["id"] in lost | back and r["id"] in old_all else dict(r)
        if r.get("principle") in drop:
            r["principle"] = old_all.get(r["id"], {}).get("principle")
        if r.get("members"):
            r["members"] = [m for m in r["members"] if m not in drop]
        out.append(r)
    return out



# ---- regress -------------------------------------------------------------------------------------
# Replay of rule cases: re-review each case's target with a rulebook and judge it.
#
# An entry passes a case if, in some run, every tested comment is matched by a finding citing the entry (or
# its principle, or for a principle one of its members).

FIELDS = ("when", "expect", "examples", "paths", "status")
EST_RUN = 1.6  # one review plus its judge, in dollars
EST_RO = 0.6   # one rule-only run (-ro) plus its rule check: ~$0.6 per sample with the full book (cx02, 2026-11-25)


def run_tag(only: set[str] | None) -> str:
    """The cache tag of rule-only runs restricted to the rule ids `only` ("" when not restricted)."""
    return "" if only is None else "#o" + hashlib.sha1(",".join(sorted(only)).encode()).hexdigest()[:8]


def cite_ids(by: dict[str, dict], i: str) -> set[str]:
    """Ids whose citation counts for entry `i` of a book (`by`: its entries by id): itself, its principle,
    a principle's members."""
    r = by.get(i, {})
    return {i, *([r["principle"]] if r.get("principle") else []), *(r.get("members") or [])}


def replay_cases(book: str, cases: list[tuple[str, dict]], reps: int, max_cost: float, cfg: Config,
           workers: int = 4, suffix: str = "", only: set[str] | None = None) -> tuple[list[dict], float]:
    """Re-review each case's target with `book` (the prompt and effort of the test's rule
    reviewer, plus `suffix`, e.g. "-rc") `reps` times; runs are cached under data/runs, so a rerun costs nothing.

    With a rule-only reviewer (suffix "-ro") the judge sees every point of the sample, as production runs
    are judged, and a run with no findings is scored without a judge call.

    `only` (rule-only reviewers): the rule check sees only these rule ids of `book`; such runs are cached
    apart, under the reviewer name plus "#o<hash of the ids>".

    Returns:
        (one row per case: entry, target, reviewer, per-run pass flags, passed), cost.
    """
    ss, cm = load_gold(cfg)
    spent, lock = [0.0], threading.Condition()  # notified when a running review ends
    reserved, est = [0.0], EST_RO if suffix.startswith("-ro") else EST_RUN * (2 if suffix else 1)  # expected cost of the reviews running now
    tag = run_tag(only)

    def reviewer_of(t: dict) -> str:
        version, _, effort = parse_reviewer(t["with"].split("#")[0])
        return f"{version}+{book}@{effort}{suffix}"

    def one(job: tuple[str, str, int]) -> tuple[tuple[str, str, int, dict | None], float]:
        """Review (unless cached) and judge `target` with reviewer `rv`, run k; None if over the cap."""
        rv, target, k = job
        mine = 0.0
        pr, c = target.split("@")
        key = next((x for x in ss if x[0] == int(pr) and x[1].startswith(c)), None)
        if key is None:
            raise ValueError(f"test target {target} is not a sample in the gold set")
        s, name = ss[key], f"{pr}-{key[1][:8]}.json"
        d = run_dir(cfg, rv + tag, k)
        d.mkdir(parents=True, exist_ok=True)
        # a failed run (unparsable output) is run again, not reused; so is one made with an older model
        cached = is_cached(cfg, rv, d / name, rerun_failed=True)
        if not cached:
            with lock:  # cached runs are always read; a new one waits until it fits with those running
                while spent[0] < max_cost and reserved[0] > 1e-6 and spent[0] + reserved[0] + est > max_cost:
                    lock.wait()
                if spent[0] >= max_cost:
                    return (rv, target, k, None), 0.0
                reserved[0] += est
            cost = 0.0
            try:
                with sample_workspace(cfg, s, f"regress{k}", reviewer_context(rv)) as (wt, base):
                    r = run_reviewer(wt, cached_pr(cfg, key[0], s["time"]), rv, only=only)
                cost = float(r.get("cost") or 0.0)
                save_run(cfg, d / name, {"pr": key[0], "commit": key[1], "base": base, **r, "model": run_models(r)})
            finally:  # always release the reservation, or the runs waiting for budget wait forever
                with lock:
                    reserved[0] = max(0.0, reserved[0] - est)  # float residue would read as a running review
                    spent[0] += cost
                    lock.notify_all()
            mine += cost
        run = json.loads((d / name).read_text())
        if run.get("findings") is None:
            return (rv, target, k, {"run": run, "score": None}), mine
        sp = cfg.data / "scores" / d.name / name
        gold = [cm[i] for i in s["gold_ids"]]
        if ruleonly_of(rv):
            ann = annotate(cfg, s, gold, str(get("annotate", "effort")))  # the whole sample, so the cache stays whole
            with lock:
                spent[0] += ann["cost"]
            mine += ann["cost"]
            if sp.exists() and set(json.loads(sp.read_text())["gold_ids"]) != set(s["gold_ids"]):
                sp.unlink()  # judged for some comments only: judge against them all
            if not run["findings"]:  # nothing to match: every point missed, no judge call
                sc = {"human": [p | {"matched_ai": []} for p in points(ann, gold)], "ai": [],
                      "gold_ids": [c["id"] for c in gold]}
                return (rv, target, k, {"run": run, "score": sc, "cached": cached}), mine
        judged = sp.exists()
        sc = score_one(cfg, run, s, gold, sp, str(get("judge", "effort")))
        with lock:
            spent[0] += 0 if judged else sc.get("cost", 0)
        mine += 0 if judged else sc.get("cost", 0)
        return (rv, target, k, {"run": run, "score": sc, "cached": cached}), mine

    jobs = sorted({(reviewer_of(t), t["target"], k) for _, t in cases for k in range(1, reps + 1)})
    res, _ = capped_map(one, jobs, workers, float("inf"),  # one() enforces max_cost itself
                        label=lambda j: f"{book} #{j[1]}" + (f" r{j[2]}" if j[2] > 1 else ""),
                        show=lambda x: "over the cap, not run" if x[3] is None else
                        ("cached" if x[3].get("cached") else "reviewed") + f", {len(x[3]['run'].get('findings') or [])} findings")
    done = {(rv, tg, k): r for rv, tg, k, r in res}

    by = {r["id"]: r for r in load_rules(book)}

    def related(i: str) -> set[str]:
        return cite_ids(by, i)

    rows = []
    for i, t in cases:
        rv, flags, anys, bads, ok_ids, verdicts = reviewer_of(t), [], [], [], related(i), []
        for k in range(1, reps + 1):
            res = done.get((rv, t["target"], k))
            if res is None or res["score"] is None:
                flags.append(None)  # not run (cost cap) or unparsable output
                continue
            cites = {f["id"] for f in res["run"]["findings"] if finding_rules(f) & set(ok_ids)}
            gold = res["score"]["gold_ids"]
            # point keys, plus their comment: a target filed before comments were split is hit by any point
            hit = {x for h in res["score"]["human"] if cites & set(h.get("matched_ai") or [])
                   for x in (hkey(res["score"], h), cid_of(hkey(res["score"], h)))}
            hit_any = {x for h in res["score"]["human"] if h.get("matched_ai")
                       for x in (hkey(res["score"], h), cid_of(hkey(res["score"], h)))}
            invalid = {a["id"] for a in res["score"].get("ai") or [] if refuted(a)}
            bads.append(len(cites & invalid))
            run = res["run"]  # the rule check's own verdict on the entry: why it did or did not fire
            verdicts += [{k2: v.get(k2) for k2 in ("applies", "violated", "why")}
                         for x in [run, *(run.get("runs") or [])] for v in x.get("verdicts") or []
                         if isinstance(v, dict) and v.get("rule") == i]
            flags.append(all(c in hit for c in t["comments"]))
            anys.append(all(c in hit_any for c in t["comments"]))
        ran = [f for f in flags if f is not None]
        rows.append({"entry": i, "target": t["target"], "comments": t["comments"], "reviewer": rv, "runs": flags,
                     "passed": any(ran) if ran else None,  # matched by a finding citing the entry (or linked)
                     "any": any(anys) if anys else None,  # matched by any finding
                     "invalid": min(bads) if bads else None,  # findings citing the entry judged invalid
                     "verdicts": verdicts})  # the rule check's verdicts on the entry, one per run
    return rows, spent[0]
