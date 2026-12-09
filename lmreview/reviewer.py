"""The reviewer agent and the public entry point `review_pr`."""

from __future__ import annotations

import fnmatch
import os
import shutil
import pathlib
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import github, llm
from .annotate import cid_of
from .parallel import ensemble
from .config import Config, get, localize_module, NAME
from .state import load_book, part_path, prompt_params, prompt_path
from .schema import SCHEMA_VERSION, SEVERITIES, Finding, SchemaError, cites, load_findings, parse_findings, to_dicts
from .workspace import TOOLS, live_workspace, pr_meta


# What people get out of the box: the current prompt and config with the book in use (lmreview/state.py).
def _default_reviewer() -> str:
    from .state import reviewer
    return reviewer()


DEFAULT_REVIEWER = os.environ.get("LMREVIEW_REVIEWER") or _default_reviewer()


_NAME = re.compile(r"([\w.-]+?)(?:\+([\w.-]+?))?(?:@([a-z]+))?(-r[co])?")


def parse_reviewer(name: str) -> tuple[str, str | None, str]:
    """A reviewer is named `<prompt>[+<rules>][@<effort>][-rc|-ro]`, e.g. `p990f2d2e+v0032@medium-rc`
    (-rc: see rulecheck_of; -ro: see ruleonly_of).

    A "#<tag>" suffix (a repeat run of the same reviewer, e.g. "#r2") is ignored.

    Returns:
        (prompt version, rulebook name or None, effort; default "high").
    """
    m = _NAME.fullmatch(name.split("#")[0])
    if not m:
        raise ValueError(f"bad reviewer name {name!r}; expected <prompt>[+<rules>][@<effort>][-rc|-ro]")
    if m[4] and not m[3]:  # else "v0b+foo-rc" is ambiguous: rulebook "foo-rc", or "foo" + rule check
        raise ValueError(f"bad reviewer name {name!r}: -rc / -ro need an explicit @<effort> before them")
    return m[1], m[2], m[3] or "high"


def rulecheck_of(name: str) -> bool:
    """Whether `name` asks for a rule-check run next to the reviews (`-rc` suffix, needs a rulebook):
    one more agent that must give a verdict on every applicable rule, merged with the reviews."""
    m = _NAME.fullmatch(name.split("#")[0])
    return bool(m and m[4] == "-rc" and m[2])


def ruleonly_of(name: str) -> bool:
    """Whether `name` is a rule-only reviewer (`-ro`, needs a rulebook): the rule-check agent alone, without
    the full review. vet uses it to check rule changes: a rule's hits come from the rule check (on the v0007
    runs every matched point found through a rule-citing finding had the rule check among its sources), so
    replaying the full review there only pays for the part no rule change touches."""
    m = _NAME.fullmatch(name.split("#")[0])
    return bool(m and m[4] == "-ro" and m[2])


def prompt_template(version: str) -> tuple[str, tuple[str, ...]]:
    """Prompt text of `version` and the extra workspace context it declares.

    A prompt may start with directive lines that are not sent to the model:
    `<!-- context: vllm -->` (extra workspace context), `<!-- rules: nowhy -->` (see rule_why) and
    `<!-- rules: checkonly -->` (see rules_in_main).
    """
    text, ctx = prompt_path(version).read_text(), ()
    while m := re.match(r"<!--\s*(context|rules):\s*([\w, .-]*?)\s*-->\n", text):
        if m[1] == "context":
            ctx = tuple(x.strip() for x in m[2].split(",") if x.strip())
        text = text[m.end():]
    return text, ctx


def rule_why(version: str) -> bool:
    """Whether prompt `version` shows each rule's "why" (on unless `<!-- rules: nowhy -->`).

    The why stays in the book as a record of where an entry comes from (like its evidence), but the
    reviewer acts on when + expect; leaving it out shortens every review's rule list (2026-11-25).
    """
    return not re.search(r"^<!--\s*rules:\s*nowhy\s*-->$", prompt_path(version).read_text(), re.M)


def rules_in_main(version: str, reviewer: str) -> bool:
    """Whether the main review gets the rulebook section. Not when prompt `version` declares
    `<!-- rules: checkonly -->` and `reviewer` runs the rule check (-rc): the rule check alone owns the rules.

    On test3 (82 samples, 2026-11-28) the main review without rules plus the rule check kept major+ and most of
    the minor/nit gain of rules in both (minor 50% vs 54%) at 21% lower cost.
    """
    text = prompt_path(version).read_text()
    return not (rulecheck_of(reviewer) and re.search(r"^<!--\s*rules:\s*checkonly\s*-->$", text, re.M))


def reviewer_context(reviewer: str) -> tuple[str, ...]:
    """Extra workspace context the reviewer's prompt needs (the judge gets the same)."""
    return prompt_template(parse_reviewer(reviewer)[0])[1]


def load_rules(name: str) -> list[dict]:
    """Rulebook `name` (state.book_path): {"id", "when", "expect", "why", "examples", "paths": [glob],
    "evidence": [comment ids], "n_prs", "status", "area",
    "kind": "principle" | "knowledge"}."""
    return load_book(name)


def rule_evidence(reviewer: str) -> set[int]:
    """Human comments the reviewer's rulebook was distilled from (all entries, retired too).

    A sample whose gold holds one of them cannot test this reviewer: the rule was written from the answer.
    """
    rules = parse_reviewer(reviewer.split("#")[0])[1]
    return {cid_of(e) for r in load_rules(rules) for e in r.get("evidence") or []} if rules else set()  # points: their comment


def changed_paths(wt: pathlib.Path) -> list[str]:
    """Paths touched by PR.diff in workspace `wt`."""
    d = (wt / "PR.diff").read_text(errors="replace") if (wt / "PR.diff").exists() else ""
    return sorted(set(re.findall(r"^diff --git a/\S+ b/(\S+)", d, re.M)))


def applicable(rules: list[dict], paths: list[str]) -> list[dict]:
    """The active rules that apply to `paths` (rules without paths always apply)."""
    use = [r for r in rules if r.get("status", "active") == "active"]
    return [r for r in use if not r.get("paths") or any(fnmatch.fnmatch(p, g) for p in paths for g in r["paths"])]


def rule_lines(use: list[dict], why: bool = True) -> list[str]:
    """One prompt line per rule: id, kind (and principle, if it is a specialization of one), text;
    with `why`, its why (rule_why)."""
    def text(r: dict) -> str:
        t = f"When {r['when']}: {r['expect']}" if r.get("expect") else r.get("rule", "")
        return t.rstrip(".") + "." + (f" Why: {r['why']}" if why and r.get("why") else "")
    return [f"- [{r['id']}] ({r.get('kind', 'principle')}" + (f", under {r['principle']}" if r.get("principle") else "")
            + f") {text(r)}" for r in use]


def rules_section(rules: list[dict], paths: list[str], why: bool = True) -> str:
    """The prompt section with the active rules that apply to `paths` (rules without paths always apply)."""
    use = applicable(rules, paths)
    if not use:
        return ""
    lines = rule_lines(use, why)
    return (f"\n\nTeam rules distilled from past {NAME} reviews. Check the change against the ones "
            "that apply; when a finding follows from a rule, put its id in the finding's \"rule\" "
            "field. A rule finding must be about code this PR adds or changes: do not raise a rule "
            "against behavior the PR leaves as it was.\n"
            + "\n".join(lines) + "\n")


def _primary_path(f: dict) -> str | None:
    locs = [x for x in f.get("locations") or [] if x.get("role") == "primary"] or list(f.get("locations") or [])
    return locs[0].get("path") if locs else None


SAME_PROMPT = """Below are pairs of code review findings on the same pull request: in each, a finding B and the
findings A of another review on the same file (or on the PR as a whole). For each pair, decide whether B is
a repeat of one of the A findings, by one test: would the change that fixes that A finding also fix B, with
nothing more to do for B? Then B is a repeat ("same": true), whatever its wording or the line it points at.
If B would need any change of its own (another place, another aspect, more than the A fix does), or you are
not sure, it is not a repeat ("same": false); being about the same code or under the same team rule is not
enough. Answer with one ```json block, "a" being the number of the A finding B repeats:
[{{"pair": <n>, "same": true | false, "a": <k or null>}}, ...]

{pairs}"""


def drop_repeats(main: list[dict], rulecheck: list[dict], confirm: bool = True) -> tuple[list[dict], float]:
    """The rule check's findings without those the main review already raised (the main review sees the
    rulebook too, but its findings rarely cite a rule). Candidates: a rule-check finding and the main
    findings on its primary file or on no file. With `confirm`, one small tool-less call ([review]
    dedupe_model, low effort) checks the candidates and keeps those that raise a different problem; on
    failure every candidate is kept. Without `confirm` only the same rule on the same file is a repeat.
    A main finding repeated by a more severe rule-check one takes its severity (in place: `main`'s dicts),
    so dropping the repeat never lowers how severe the problem is rated.

    Returns:
        (the rule-check findings kept, the call's cost).
    """
    def near(f: dict) -> list[dict]:
        p = _primary_path(f)
        if not confirm:
            return [g for g in main if g.get("rule") and g.get("rule") == f.get("rule") and _primary_path(g) == p]
        return [g for g in main if _primary_path(g) in (p, None) or p is None]
    cand = [(k, f, a) for k, f in enumerate(rulecheck) if (a := near(f))]
    if not cand:
        return list(rulecheck), 0.0
    drop, cost = {k for k, _, _ in cand}, 0.0
    if confirm:
        brief = lambda f: f"{f.get('title', '')}: {str(f.get('body', ''))[:600]}"  # noqa: E731
        pairs = "\n\n".join(f"Pair {n}:\n" + "\n".join(f"A{j}: {brief(g)}" for j, g in enumerate(a, 1))
                             + f"\nB: {brief(f)}" for n, (_, f, a) in enumerate(cand, 1))
        r = llm.run(SAME_PROMPT.format(pairs=pairs), "low", model=str(get("review", "dedupe_model")))
        cost = r.get("cost") or 0.0
        try:
            same = {int(x["pair"]): x.get("a") for x in llm.extract_json(r.get("text") or "") if x.get("same") is True}
            drop, match = set(), {}
            for n, (k, f, a) in enumerate(cand, 1):
                if n in same:
                    drop.add(k)
                    m = re.fullmatch(r"\s*A?(\d+)\s*", str(same[n]), re.I)
                    j = int(m.group(1)) if m else None
                    # which A it repeats; unsaid or unreadable: the only one, else none is rated up
                    match[k] = [a[j - 1]] if j and 1 <= j <= len(a) else a if len(a) == 1 else []
        except (ValueError, TypeError, KeyError):
            drop, match = set(), {}
    else:
        match = {k: a for k, _, a in cand}
    rank = lambda f: SEVERITIES.index(f["severity"]) if f.get("severity") in SEVERITIES else 9  # noqa: E731
    for k in drop:
        for g in match.get(k, []):
            if rank(rulecheck[k]) < rank(g):
                g["severity"] = rulecheck[k]["severity"]
    return [f for k, f in enumerate(rulecheck) if k not in drop], cost


GROUP_PROMPT = """Below are the findings of {n} independent AI reviews of the same pull request, each with an id
"<review>.<finding>". Several reviews often raise the same problem in different words, at different places
(another file, a caller, the PR as a whole) or split into parts. Group the findings that raise the same
underlying problem; a finding that raises a problem no other finding raises is a group of its own. Two
findings about the same code but different problems are different groups. Do not judge whether a finding
is right. Answer with one ```json block listing every id exactly once:
{{"groups": [["1.f1", "3.f2"], ["2.f4"], ...]}}

{items}"""


def merge_reviews(runs: list[list[dict]]) -> tuple[list[dict], float, str | None]:
    """Merge the findings of several independent main reviews (deep review) by grouping them: one call
    ([review] dedupe_model, low effort) sees every finding and groups those that raise the same problem; it
    groups ids, it never rewrites a finding. Per group the finding kept is the most severe (then the longest
    body), with "support" = how many reviews raised the problem and "sources" = the ids of the group. Ids the
    call leaves out stay as groups of their own; when the call fails, nothing is merged.

    Returns:
        (the merged findings, the call's cost, the error when the call failed and nothing was merged).
    """
    tagged = {f"{i}.{f.get('id') or k}": (i, f) for i, run in enumerate(runs, 1) for k, f in enumerate(run, 1)}
    if len(runs) < 2 or not tagged:
        return [{**f, "support": 1, "sources": [t]} for t, (_, f) in tagged.items()], 0.0, None

    def line(t: str, f: dict) -> str:
        where = _primary_path(f) or f.get("scope") or "pr"
        return f"[{t}] ({f.get('severity')}, {where}) {f.get('title', '')}: {str(f.get('body', ''))[:600]}"
    cost, groups, error = 0.0, [], None
    try:
        r = llm.run(GROUP_PROMPT.format(n=len(runs), items="\n".join(line(t, f) for t, (_, f) in tagged.items())),
                    "low", model=str(get("review", "dedupe_model")))
        cost = r.get("cost") or 0.0
        seen: set = set()
        for g in (llm.extract_json(r.get("text") or "") or {}).get("groups") or []:
            g = [t for t in dict.fromkeys(map(str, g)) if t in tagged and t not in seen]
            seen.update(g)
            if g:
                groups.append(g)
        groups += [[t] for t in tagged if t not in seen]
    except Exception as e:  # noqa: BLE001  a failed merge keeps every finding: a repeat beats a loss
        groups, error = [[t] for t in tagged], str(e) or type(e).__name__
    out = []
    for g in groups:
        best = min(g, key=lambda t: (SEVERITIES.index(tagged[t][1].get("severity", "nit"))
                                     if tagged[t][1].get("severity") in SEVERITIES else 9,
                                     -len(str(tagged[t][1].get("body", "")))))
        out.append({**tagged[best][1], "support": len({tagged[t][0] for t in g}), "sources": g})
    return out, cost, error


def new_major(merged: list[dict], run: int) -> int:
    """How many merged problems rated blocker/major only review `run` (1-based) raised: what that review
    added at major+ (a deep review stops when a review adds none)."""
    return sum(1 for f in merged if f.get("severity") in ("blocker", "major")
               and all(t.split(".", 1)[0] == str(run) for t in f.get("sources") or ["?"]))


def run_reviewer(wt: pathlib.Path, raw: dict, reviewer: str = DEFAULT_REVIEWER,
                 only: set[str] | None = None, deep: int = 1) -> dict:
    """Run `reviewer` (see parse_reviewer) in workspace `wt` for PR `raw`.

    Returns:
        {"schema_version", "findings": list of schema.Finding dicts | None (None = output not
         parsable or not schema-valid, see "error"), "error", "raw": text, "cost", "turns",
         "denials", "effort", "version", "rules", "reviewer"}. With -rc the findings of the main review
        and the rule check stand side by side, each with "support" 1; "parallel" = 2, "runs" = each
        run's findings/error/cost, "cost" = both runs plus the dedupe call.

    `only`: with a rule-only reviewer (-ro), check only these rule ids of the book (vet uses it).
    `deep`: a deep review of at most this many independent main reviews (deep_review); each main finding's
    "support" says how many raised it, and the result has "deep" (reviews run). The rule check runs once.
    """
    version, rules, effort = parse_reviewer(reviewer.split("#")[0])
    if re.fullmatch(r"p[0-9a-f]{8}", version):
        from .state import prompt_id
        if version != prompt_id():  # an older id's saved prompts may need tools, a merge agent or other params
            raise ValueError(f"{version} is not the current prompt ({prompt_id()}): its cached runs stay readable, "
                             "but new runs need the current prompt")
        prompt_id(save=True)  # keep the text of every prompt a run used
    prompt = prompt_template(version)[0].format(**pr_meta(raw))
    use = applicable(load_rules(rules), changed_paths(wt)) if rules else []
    if only is not None:  # a rule-only run on some rules of the book (vet: the changed ones and their links)
        if not ruleonly_of(reviewer):
            raise ValueError("only= is for rule-only (-ro) reviewers")
        use = [r for r in use if r["id"] in only]
    if rules and rules_in_main(version, reviewer):
        sec = rules_section(load_rules(rules), changed_paths(wt), rule_why(version))
        prompt = prompt.replace("\nFinish with one JSON block", sec + "\nFinish with one JSON block", 1) \
            if "\nFinish with one JSON block" in prompt else prompt + sec
    meta = {"schema_version": SCHEMA_VERSION, "effort": effort, "version": version, "rules": rules,
            "reviewer": reviewer}
    n, rc, ro = max(1, deep), rulecheck_of(reviewer) and bool(use), ruleonly_of(reviewer)
    tools = TOOLS

    def once() -> dict:
        return _parsed(llm.run(prompt, effort, cwd=str(wt), tools=tools))

    def side_by_side(ok: list[dict]) -> dict:
        """The runs' findings side by side, ids made unique as "<run>.<id>"."""
        # copies: drop_repeats rates them up in place, and the runs' own findings stay as each run gave them
        copy = {id(f): dict(f) for x in ok if x.get("kind") != "rulecheck" for f in x["findings"]}
        main = list(copy.values())
        cost, kept = 0.0, {}
        for i, x in enumerate(ok):
            if x.get("kind") == "rulecheck":
                kept[i], c = drop_repeats(main, x["findings"])
                cost += c
        fs = [{**copy.get(id(f), f), "id": f"{i}.{f.get('id') or k}", "support": 1}
              for i, x in enumerate(ok, 1) for k, f in enumerate(kept.get(i - 1, x["findings"]), 1)]
        return {"findings": fs, "error": None, "raw": "", "cost": cost, "turns": 0, "denials": [], "usage": {}}

    def rulecheck() -> dict:
        """The rule-check agent: a verdict on every rule that applies, so a long rulebook cannot crowd rules
        out. It reads the diff and discussion without tools, on a long book after a picking stage
        (rule_stage). The whole book is its system prompt, the same text for every PR, so every call after
        the first reads it from the prompt cache; the PR's context and the rule ids to check follow. A diff too
        large for the prompt is left in the workspace and the check gets read-only tools (rulecheck_context)."""
        t = part_path(version, "rulecheck").read_text()
        ctx, big = rulecheck_context(wt)
        rtools = TOOLS if big else ""
        rce = str(prompt_params(version)["rulecheck_effort"])  # its own effort, part of the prompt id
        rsys = book_system(load_rules(rules), rule_why(version))

        def one(rules_: list[dict]) -> dict:
            check, pick = rule_stage(version, rules_, ctx, raw, rce, rsys)
            ids = [x["id"] for x in check]
            p = t.format(rule_ids=", ".join(ids), context=ctx, **pr_meta(raw))
            r = _parsed(llm.run(p, rce, cwd=str(wt), tools=rtools, system=rsys), rulecheck=True, checked=ids,
                        rule_sev=rule_severities(check))
            if pick:  # rules left out in stage 1 get a verdict too: not applicable
                left = [x["id"] for x in rules_ if x not in check]
                r["verdicts"] = list(r.get("verdicts") or []) + [
                    {"rule": i, "applies": False, "violated": False, "why": "not picked from its when-line"} for i in left]
                r.update(cost=r["cost"] + pick["cost"], usage=llm.add_usage(r.get("usage"), pick.get("usage")),
                         stage={"picked": [x["id"] for x in check], "left": left, "cost": pick["cost"]})
            return r

        return one(use)

    if ro:  # the rule check alone; no applicable rule: nothing to check, no run
        r = rulecheck() if use else {"findings": [], "error": None, "raw": "", "cost": 0.0, "turns": 0,
                                     "denials": [], "usage": {}, "kind": "rulecheck", "verdicts": []}
        if r["findings"] is not None:
            r["findings"] = [{**f, "support": 1} for f in r["findings"]]
        return {**r, **meta}
    if deep > 1:
        return {**deep_review(once, rulecheck if rc else None, deep), **meta}
    e = ensemble(once, n, side_by_side, ok=lambda x: x["findings"] is not None,
                 extra=[rulecheck] if rc else [])
    if n == 1 and not rc:
        return {**e.result, **meta}
    n += rc  # the rule check counts as a run for "support"
    out = dict(e.result)
    if not e.merged and out["findings"] is not None:  # one usable run, or the merge failed: unmerged
        out["findings"] = [{**f, "support": 1} for f in out["findings"]]
    merge_cost = e.merge["cost"] if e.merge else 0.0
    usage = llm.add_usage(*(x.get("usage") for x in e.runs), e.merge.get("usage") if e.merge else None)
    keep = {"parallel": n, "merged": e.merged, "merge_cost": merge_cost, "usage": usage,
            "merge_error": None if e.merged or not e.merge else e.merge["error"],
            # raw kept per run so scripts/reparse_invalid.py can recover any of them
            "runs": [{k: x[k] for k in RUN_KEYS if k in x} for x in e.runs]}
    return {**out, "cost": sum(x["cost"] for x in e.runs) + merge_cost, **keep, **meta}


RUN_KEYS = ("findings", "error", "raw", "cost", "turns", "kind", "verdicts", "usage", "stage", "model")


def deep_review(once: Callable[[], dict], rulecheck: Callable[[], dict] | None, most: int) -> dict:
    """A deep review: independent main reviews (`once`), merged by merge_reviews, beside one rule check.
    Two reviews and the rule check start at once; then one more review at a time, while the last review
    added a blocker/major problem no earlier one raised (new_major), up to `most` reviews. Reviews never
    see each other's findings: what makes another one worth running is that it looks independently.

    Returns:
        run_reviewer's fields: "findings" (main ones with "support" = reviews that raised them, then the
        rule check's that do not repeat them), "deep" = reviews run, "deep_max", "runs", "cost", "usage".
    """
    def safe(call: Callable[[], dict]) -> dict | None:
        try:
            return call()
        except Exception:  # noqa: BLE001  a failed review must not sink the others
            return None
    with ThreadPoolExecutor(3) as ex:
        rc = ex.submit(safe, rulecheck) if rulecheck else None
        done = list(ex.map(lambda _: safe(once), range(min(2, most))))
        merged, mcost, at, error = [], 0.0, 0, None  # `merged` is of the first `at` usable reviews
        while True:
            good = [x for x in done if x and x["findings"] is not None]
            if len(good) >= 2 and at != len(good):  # a new usable review: merge again
                merged, c, error = merge_reviews([x["findings"] for x in good])
                mcost, at = mcost + c, len(good)
                if error or new_major(merged, len(good)) == 0:  # no merge: cannot tell what it added, stop
                    break
            if len(done) >= most:
                break
            done.append(safe(once))
        rcr = rc.result() if rc else None
    good = [x for x in done if x and x["findings"] is not None]
    if not good:
        bad = next((x for x in done if x), None)
        return {**(bad or {"findings": None, "error": "every review failed", "raw": "", "cost": 0.0, "turns": 0,
                           "denials": [], "usage": {}}), "deep": len(done), "deep_max": most}
    if len(good) == 1:
        merged = [{**f, "support": 1, "sources": [f"1.{f.get('id') or k}"]} for k, f in enumerate(good[0]["findings"], 1)]
    fs = [{**f, "id": f["sources"][0]} for f in merged]
    cost = mcost
    if rcr and rcr["findings"] is not None:
        try:
            kept, c = drop_repeats(fs, rcr["findings"])
        except Exception:  # noqa: BLE001  the paid reviews must not be lost to the dedupe call
            kept, c = rcr["findings"], 0.0
        cost += c
        fs += [{**f, "id": f"rc.{f.get('id') or k}", "support": 1} for k, f in enumerate(kept, 1)]
    runs = [x for x in done if x] + ([rcr] if rcr else [])
    return {"findings": fs, "error": None, "raw": "", "turns": 0, "denials": [],
            "cost": sum(x["cost"] for x in runs) + cost, "merge_cost": cost, "merged": len(good) > 1 and not error,
            "merge_error": error,
            "usage": llm.add_usage(*(x.get("usage") for x in runs)), "parallel": len(good) + bool(rcr),
            "deep": len(good), "deep_max": most,
            "runs": [{k: x[k] for k in RUN_KEYS if k in x} for x in runs]}


SYMBOLS_MAX, SYMBOL_LINES, SYMBOLS_CHARS = 25, 8, 14000  # names looked up, lines per name, section size
SYMBOL_FILES = 12  # files listed per name beyond its shown lines
_SRC = tuple(get("project", "source_globs"))
_COMMON = {"self", "None", "True", "False", "return", "import", "from", "class", "def", "init", "main", "test",
           "args", "kwargs", "data", "value", "name", "type", "list", "dict", "self.", "config"}


def diff_symbols(diff: str) -> list[str]:
    """Names a rule may need to check outside the diff: functions and classes the diff defines or
    changes, and identifiers in backticks on changed lines of docs (what the docs claim about code).
    Doc names first, then definitions, at most SYMBOLS_MAX."""
    docs, defs, path = [], [], ""
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = line.rsplit(" b/", 1)[-1]
            continue
        if line.startswith(("+++ a/", "+++ b/", "--- a/", "--- b/", "+++ /dev/null", "--- /dev/null")):
            continue
        if line.startswith("@@"):
            m = re.search(r"\b(?:def|class)\s+(\w+)", line)
            if m:
                defs.append(m.group(1))
            continue
        if not line[:1] in "+-" or line[:3] in ("+++", "---"):
            continue
        if path.endswith((".md", ".rst")):
            docs += [x.strip("()") for x in re.findall(r"`([A-Za-z_][\w.]*(?:\(\))?)`", line)]
        else:
            defs += re.findall(r"^[+-]\s*(?:async\s+)?(?:def|class)\s+(\w+)", line)
    out = []
    for x in docs + defs:
        x = x.split(".")[-1]
        # a code name: has an underscore or inner capital (skips words like "cuda", "auto", "torch")
        if len(x) >= 4 and x not in _COMMON and x not in out and ("_" in x.strip("_") or re.search(r"[a-z][A-Z]", x)):
            out.append(x)
    return out[:SYMBOLS_MAX]


def symbol_context(wt: pathlib.Path, diff: str) -> str:
    """Where the diff's names are defined and used in the repository at this commit (grep), so the
    tool-less rule check can verify claims that reach outside the diff (callers, which modes use a
    function). Every name gets the same share of SYMBOLS_CHARS (definitions first, then uses outside
    tests). Empty when the diff names nothing to look up."""
    found = []
    for name in diff_symbols(diff):
        try:
            r = subprocess.run(["grep", "-rnwI", *[f"--include={g}" for g in _SRC], "--exclude-dir=vllm",
                                "--exclude-dir=dev", "--exclude=PR_HISTORY.md", "--", name, "."],
                               cwd=wt, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired):
            continue
        hits = [h[2:] if h.startswith("./") else h for h in r.stdout.splitlines()]
        if not hits:
            continue
        hits.sort(key=lambda h: (not re.search(rf"\b(def|class)\s+{re.escape(name)}\b", h), "test" in h.split(":")[0]))
        found.append((name, hits))
    if not found:
        return ""
    per = max(2, min(SYMBOL_LINES, SYMBOLS_CHARS // (len(found) * 150)))  # lines per name, to fit the budget
    lines: list[str] = []
    for n_done, (name, hits) in enumerate(found):
        if sum(len(x) + 1 for x in lines) > SYMBOLS_CHARS:
            lines.append(f"(not shown: {', '.join(x for x, _ in found[n_done:])})")
            break
        files: dict[str, int] = {}
        for h in hits:
            files[h.split(":")[0]] = files.get(h.split(":")[0], 0) + 1
        lines += [f"## {name} ({len(hits)} lines in {len(files)} files)"] + [h[:140] for h in hits[:per]]
        if len(hits) > per:  # the rest as the files they are in: which modules and paths use the name
            rest = sorted(files, key=lambda f: ("test" in f, f))
            lines.append("also in: " + ", ".join(f"{f} ({files[f]})" for f in rest[:SYMBOL_FILES])
                         + (f", ... {len(rest) - SYMBOL_FILES} more files" if len(rest) > SYMBOL_FILES else ""))
    return "\n".join(lines)


BOOK_HEAD = ("You check pull requests of LMCache against the team's review rules, distilled from past reviews. "
             "A principle applies to any code; a knowledge entry tells you where in LMCache a principle bites. "
             "When an entry names its principle, check both. The rules:\n")


def book_system(rules: list[dict], why: bool) -> str:
    """The rule check's system prompt: every active rule of the book, in book order. It depends on the book
    alone, not on the PR, so the calls of every PR share it as a cached prompt prefix (the cache does not
    depend on the working directory)."""
    act = [r for r in rules if r.get("status", "active") == "active"]
    return BOOK_HEAD + "\n".join(rule_lines(act, why)) + "\n"


# The rule check reads the whole diff and discussion in its prompt, without tools. Past these sizes (chars) the
# prompt is too long and the rule check fails (silently in -rc, where the main review still runs): seen 2026-12-05
# on a 3.7 MB diff from a stale base. Such a diff stays in the workspace and the check reads it with read-only
# tools; cutting files instead would hide what some rules ask about (tests, docs). Every other rule check reads
# exactly what it read before, so its runs and the prompt id are unchanged.
DIFF_CHARS, HISTORY_CHARS = 240_000, 40_000
BIG_DIFF = ("This PR's diff is too large to include here. Unlike what is said above, you have read-only tools "
            "(Read, Grep, Glob) in a copy of the repository at this PR's commit, where PR.diff is the full diff. "
            "For each rule to check, find the changed code it concerns: grep PR.diff for the paths and names "
            "involved and read those hunks, or read the changed files. Every changed file, with its added and "
            "removed lines:")


def diff_files(diff: str) -> list[tuple[str, int, int]]:
    """(path, added lines, removed lines) of every file in a `git diff` text, in diff order."""
    out: list[tuple[str, int, int]] = []
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            out.append((line.rsplit(" b/", 1)[-1], 0, 0))
        elif out and line[:1] in "+-" and not line.startswith(("+++ ", "--- ")):
            p, a, d = out[-1]
            out[-1] = (p, a + (line[0] == "+"), d + (line[0] == "-"))
    return out


def rulecheck_context(wt: pathlib.Path) -> tuple[str, bool]:
    """What the rule check reads: the PR's diff, the review discussion so far, and where the names the diff
    defines or its docs mention are defined and used in the repository (symbol_context). A diff over
    DIFF_CHARS is replaced by its file list and a note that it is in PR.diff, to read with tools.

    Args:
        wt: the sample's workspace (PR.diff, PR_HISTORY.md, the source tree at the commit).

    Returns:
        (the prompt text as markdown sections, whether the check needs tools to read the diff).
    """
    diff = (wt / "PR.diff").read_text(errors="replace")
    big = len(diff) > DIFF_CHARS
    if big:
        fs = diff_files(diff)
        parts = [f"# PR.diff ({len(fs)} files, {len(diff)} chars)\n{BIG_DIFF}\n```\n"
                 + "\n".join(f"{p} +{a} -{d}" for p, a, d in fs) + "\n```"]
    else:
        parts = ["# PR.diff\n```diff\n" + diff + "\n```"]
    h = wt / "PR_HISTORY.md"
    if h.exists():
        hist = h.read_text(errors="replace")
        if len(hist) > HISTORY_CHARS:  # the latest discussion matters most
            hist = "(earlier discussion cut to fit)\n" + hist[-HISTORY_CHARS:]
        parts.append("# PR_HISTORY.md (the review discussion so far)\n" + hist)
    sym = symbol_context(wt, diff)
    if sym:
        parts.append("# SYMBOLS (grep of the repository at this commit: where names from the diff and its docs are "
                     "defined and used; may be incomplete)\n```\n" + sym + "\n```")
    return "\n\n".join(parts), big


def rule_stage(version: str, use: list[dict], ctx: str, raw: dict, effort: str,
               system: str | None) -> tuple[list[dict], dict | None]:
    """Stage 1 of a rule check on a long rulebook: when the rules in `use` total more words than [review]
    rulecheck_stage_words, one call picks from their "when" lines the rules this PR could be in.

    Args:
        version: the prompt version (its rulepick.md part).
        use: the rules that apply to the PR's paths.
        ctx: the diff and discussion (rulecheck_context).
        raw: the PR, for its number and title.
        effort: thinking effort of the call.
        system: the system prompt of the rule check (the whole book, book_system).

    Returns:
        (the rules to check in full, the picking call's {"cost", "usage"} or None when not staged; a
         failed or empty pick checks every rule).
    """
    words = sum(len(f"{r.get('when', '')} {r.get('expect', '')} {r.get('why', '') if rule_why(version) else ''}".split())
                for r in use)
    if words <= int(prompt_params(version)["rulecheck_stage_words"]):
        return use, None
    t = part_path(version, "rulepick").read_text()
    try:
        res = llm.run(t.format(rule_ids=", ".join(r["id"] for r in use), context=ctx, **pr_meta(raw)),
                      effort, tools="", system=system)
    except Exception:  # a failed pick checks every rule rather than losing the rule check
        return use, None
    try:
        ids = {x for x in (llm.extract_json(res["text"]) or {}).get("picked") or [] if isinstance(x, str)}
    except (ValueError, AttributeError, TypeError):
        ids = set()
    pick = {"cost": res.get("cost") or 0.0, "usage": res.get("usage")}
    chosen = [r for r in use if r["id"] in ids]
    return (chosen or use), pick


def rule_severities(rules: list[dict]) -> dict[str, str]:
    """{rule id: severity} from the annotated human points each rule was learned from (the highest);
    {} when this checkout has no annotations."""
    try:
        from .annotate import entry_severity, severities
        sev = severities(Config())
        return {r["id"]: s for r in rules if (s := entry_severity(r, sev))}
    except Exception:  # noqa: BLE001  no data dir / annotations: the default applies
        return {}


def _unfiled(verdicts: object, findings: list, rule_sev: dict[str, str] | None = None) -> list[dict]:
    """PR-level findings for rules judged violated that no rule-check finding cites, built from the
    verdict's `why`, so a violation the model judged but did not write up still reaches the merge. Its
    severity is that of the human points the rule was learned from (`rule_sev`), else minor."""
    cited = {r for f in findings if isinstance(f, dict) for r in cites(f)}
    vs = [v for v in verdicts or [] if isinstance(v, dict) and v.get("violated") and v.get("rule")
          and v["rule"] not in cited]
    return [{"id": f"rv{i}", "severity": (rule_sev or {}).get(v["rule"], "minor"), "scope": "pr", "title": f"Violates team rule {v['rule']}",
             "body": str(v.get("why") or ""), "locations": [], "rule": v["rule"]} for i, v in enumerate(vs, 1)]


def _parsed(r: dict, rulecheck: bool = False, checked: list[str] | None = None,
            rule_sev: dict[str, str] | None = None) -> dict:
    """One llm.run result as run-file fields: findings (None if unparsable) and the error; a rule check
    (rulecheck.md output: {"applies", "findings"}) also keeps a verdict per checked rule: those listed in
    "applies" apply, the other `checked` ones do not."""
    findings, error, verdicts = None, None, None
    try:
        obj = llm.extract_json(r["text"])
        if rulecheck:
            if not isinstance(obj, dict):
                raise SchemaError("rule check output must be an object with applies and findings")
            keep = (lambda i: i in set(checked)) if checked is not None else (lambda i: True)  # noqa: E731
            ap = {v["rule"]: v for v in obj.get("applies") or [] if isinstance(v, dict) and keep(v.get("rule"))}
            verdicts = [{"rule": i, "applies": True, "violated": bool(v.get("violated")), "why": v.get("why", "")}
                        for i, v in ap.items()] + \
                [{"rule": i, "applies": False, "violated": False, "why": "not listed as applying"}
                 for i in checked or [] if i not in ap]
            # the book is the whole system prompt: keep only what is about the rules this call checks
            obj = [f for f in obj.get("findings") or [] if not isinstance(f, dict) or keep(f.get("rule"))]
            obj = obj + _unfiled(verdicts, obj, rule_sev)
        findings = to_dicts(parse_findings(obj))
    except (ValueError, SchemaError) as e:  # SchemaError is a ValueError; kept explicit for clarity
        error = str(e)
    out = {"findings": findings, "error": error, "raw": r["text"], "cost": r["cost"], "turns": r["turns"],
           "denials": r["denials"], "usage": r.get("usage") or {}, "model": r.get("model")}
    return out | ({"kind": "rulecheck", "verdicts": verdicts} if rulecheck else {})


def review_pr(pr: int, commit: str | None = None, reviewer: str = DEFAULT_REVIEWER,
              cfg: Config | None = None, deep: int = 1, prior: dict | None = None, base: str = "auto") -> dict:
    """Review PR `pr` as it is now (or at `commit`). Read-only: nothing is posted to GitHub.
    `deep` > 1: that many independent main reviews, merged (run_reviewer). `prior`: the PR's last review
    record (an earlier head): the review is a follow-up of it (followup.follow_up, docs/followup-review.md).
    `base`: what it is reviewed against (workspace.resolve_base): by default only its own layer when it is
    stacked on another open PR of its author.

    Returns:
        run_reviewer's dict plus "pr", "title", "commit", "base", "base_from".
    """
    cfg = cfg or Config()
    missing = [t for t in ("claude", "gh", "git") if not shutil.which(t)]
    if missing:
        raise RuntimeError(f"lmreview needs {', '.join(missing)} on PATH (claude: logged in; gh: `gh auth login`)")
    raw = github.fetch_pr(pr)
    with live_workspace(cfg, raw, commit, reviewer_context(reviewer), base) as (wt, c, base, base_from):
        out = run_reviewer(wt, raw, reviewer, deep=deep)
        if prior and out["findings"] is not None and prior.get("commit"):  # the same head too: a confirmation
            from .followup import follow_up
            out = follow_up(wt, raw, {**out, "commit": c}, prior, cfg.repo,
                            f"{github.REPO_OWNER}/{github.REPO_NAME}", out.get("effort") or "medium")
        if out["findings"] is not None:  # after the follow-up: "clean" as handoff.decide will see it
            try:
                out["screen"] = screen(wt, raw, cfg, base, c, out)
            except Exception as e:  # noqa: BLE001  the paid review must not be lost; an unscreened one is not ready
                out["screen"] = {"hits": [], "check": None, "error": str(e) or type(e).__name__}
            out["cost"] = (out.get("cost") or 0.0) + (out["screen"].get("check") or {}).get("cost", 0.0)
    from .state import book_label, book_seed
    return {"pr": pr, "title": raw["title"], "commit": c, "base": base, "base_from": base_from,
            "repo": f"{github.REPO_OWNER}/{github.REPO_NAME}",
            "rules_label": book_label(parse_reviewer((out.get("reviewer") or reviewer).split("#")[0])[1]),
            "rules_seed": book_seed(), **out}


def review_local(src: str | pathlib.Path = ".", commit: str = "HEAD", reviewer: str = DEFAULT_REVIEWER,
                 cfg: Config | None = None, deep: int = 1, base: str | None = None) -> dict:
    """Review a local branch that has no PR yet: `commit` of the git checkout `src` against `base` (default:
    where it forked from the base branch). Read-only, local output only. The commit messages stand in for the
    PR description; there is no discussion, and no prompt-injection screen (the author is the one asking).

    Returns:
        run_reviewer's dict plus "pr" (None), "local" ({"path", "commit"}), "title", "commit", "base",
        "base_from".
    """
    from .workspace import local_workspace
    cfg = cfg or Config()
    src = pathlib.Path(src).resolve()
    with local_workspace(cfg, src, commit, base, reviewer_context(reviewer)) as (wt, c, b, raw):
        out = run_reviewer(wt, raw, reviewer, deep=deep)
    from .state import book_label, book_seed
    return {"pr": None, "local": {"path": str(src), "commit": commit}, "title": raw["title"], "commit": c,
            "base": b, "base_from": {"kind": "commit" if base else "branch", "auto": False, "note": ""},
            "repo": f"{github.REPO_OWNER}/{github.REPO_NAME}",
            "rules_label": book_label(parse_reviewer((out.get("reviewer") or reviewer).split("#")[0])[1]),
            "rules_seed": book_seed(), **out}


def screen(wt: pathlib.Path, raw: dict, cfg: Config, base: str, c: str, out: dict) -> dict:
    """The prompt-injection screen of the PR (poison.py): the pattern scan always; the model check when the
    scan hit or the review has no blocker/major (a clean review is the one that could hand the PR on).

    Returns:
        {"hits": [...], "check": poison.check's result or None}.
    """
    from . import poison
    from .handoff import open_severe
    texts = poison.author_texts(raw, (wt / "PR.diff").read_text(), (wt / "PR_HISTORY.md").read_text(),
                                poison.commit_messages(cfg.repo, base, c))
    files = [x["path"] for x in (raw.get("files") or {}).get("nodes") or []]
    hits = poison.scan(texts, files)
    clean = not any(open_severe(out))
    return {"hits": hits, "check": poison.check(texts) if hits or clean else None}


def github_review(r: dict, inline: bool = True, cfg: Config | None = None) -> dict:
    """review_pr's result `r` as a GitHub review payload (ghreview.build): a summary and inline comments."""
    from . import ghreview
    cfg = cfg or Config()
    book = parse_reviewer(r["reviewer"].split("#")[0])[1] if r.get("reviewer") else None
    rules = {x["id"]: x for x in load_rules(book)} if book else {}
    from .provenance import sources
    rules = {k: x | {"_sources": sources(x, cfg)} for k, x in rules.items()}  # where each rule was learned (ghreview)
    diff = subprocess.run(["git", "-C", str(cfg.repo), "diff", "-U3", "-M", "--no-color", r["base"], r["commit"]],
                          capture_output=True, text=True, check=True).stdout
    # $LMREVIEW_BOOK_URL: where `lmreview watch` publishes this repository's rulebooks (<url>/<vNNNN>.md)
    base = os.environ.get("LMREVIEW_BOOK_URL")
    return ghreview.build(r, load_findings(r) or [], diff, rules, r.get("repo") or f"{github.REPO_OWNER}/{github.REPO_NAME}",
                          inline, f"{base}/{book}.md" if base and book else None)


def to_markdown(r: dict) -> str:
    """Render a review: blocker/major in full, minor/nit folded; each item shows scope and places."""
    what = f"#{r['pr']}: {r.get('title', '')}" if r.get("pr") else r.get("title", "")
    head = [f"# AI review of {what}", "",
            f"commit `{r['commit'][:10]}` vs base `{r['base'][:10]}` · reviewer "
            f"{r.get('reviewer') or str(r.get('version')) + '@' + str(r.get('effort'))}"
            + (f" · rules: {r['rules_label']}" if r.get("rules_label") else "")
            + (f" (seeded from {r['rules_seed']})" if r.get("rules_seed") else "") + f" · ${r['cost']:.2f}", ""]
    from .ghreview import base_text
    if layer := base_text(r):
        head += [layer, ""]
    fs = load_findings(r)
    if fs is None:
        return "\n".join(head + [f"Could not parse the reviewer output ({r.get('error')}):", "", r["raw"]])
    if not fs and not r.get("followup"):
        return "\n".join(head + ["No findings."])
    fs.sort(key=lambda f: SEVERITIES.index(f.severity))
    book = parse_reviewer(r["reviewer"].split("#")[0])[1] if r.get("reviewer") else None
    rules = {x["id"]: x for x in load_rules(book)} if book else {}
    cited = [f for f in fs if f.rule or f.rules]
    if cited:
        head += [f"{len(cited)} of {len(fs)} findings follow a team rule ({r.get('rules_label') or book or 'no rulebook'}).", ""]

    def rule_line(rule: str) -> str:
        x = rules.get(rule)
        if x is None:  # the model named an id that is not in the reviewer's rulebook
            return f"Rule: `{rule}` (not in {book or 'any rulebook'})"
        return f"Rule: `{rule}` · when {x.get('when') or x.get('rule', '')}"

    n, deep = r.get("parallel") or 1, r.get("deep") or 0
    if deep > 1:  # deep review: main findings say how many of the independent reviews raised them
        fs.sort(key=lambda f: (SEVERITIES.index(f.severity), -(f.support or 1) if not (f.rule or f.rules) else 0))
        head += [f"Deep review: {deep} independent main reviews (up to {r.get('deep_max') or deep}; it stops when a "
                 "review adds no new blocker/major problem), merged; each of their findings shows how many raised it "
                 "(more = more likely real). Rule-check findings are marked by their rule.", ""]
    elif n > 1:  # merged parallel review: within a severity, what more runs agree on comes first
        fs.sort(key=lambda f: (SEVERITIES.index(f.severity), -(f.support or 1)))
        head += ["Main review and rule check side by side; each finding shows how many of them raised it.", ""]

    def item(f: Finding) -> list[str]:
        if deep > 1:
            found = "" if f.rule or f.rules else f" · found by {f.support or 1}/{deep} reviews"
        else:
            found = f" · found by {f.support or 1}/{n} runs" if n > 1 else ""
        out = [f"### [{f.severity}] {f.title}", f"*{f.scope}* · `{f.where()}`{found}", "", f.body, ""]
        for rule in f.rules or ([f.rule] if f.rule else []):
            out += [rule_line(rule), ""]
        rel = [l for l in f.locations if l.role == "related"]
        if rel:
            out += ["Related: " + ", ".join(f"`{l.path}" + (f":{l.start}" if l.start else "") + "`" for l in rel), ""]
        if f.suggestion:
            out += ["Suggestion: " + f.suggestion, ""]
        return out

    main = [x for f in fs if f.severity in ("blocker", "major") for x in item(f)]
    rest = [f for f in fs if f.severity not in ("blocker", "major")]
    from .followup import progress_lines
    out = head + progress_lines(r) + (main or ["No blocker/major findings.", ""])
    if rest:
        out += [f"<details><summary>{len(rest)} minor/nit findings</summary>", ""]
        out += [x for f in rest for x in item(f)] + ["</details>"]
    return "\n".join(out)

localize_module(globals())  # the prompts above name the project of [project] (config.py)
