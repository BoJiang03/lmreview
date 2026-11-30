"""A review as GitHub shows one: a summary plus one inline comment per finding, posted in one call
(POST /repos/{owner}/{repo}/pulls/{n}/reviews, event COMMENT: it neither approves nor blocks).

GitHub accepts an inline comment only on a line of the PR's diff (a changed line or one of the three
context lines around it), and a multi-line comment only within one hunk. A finding whose primary place is
not in the diff (scope pr / file, or code outside the diff) goes into the summary instead.

Every body carries history.AI_MARK, so `lmreview sync` never takes these comments for a human's.
"""

from __future__ import annotations

import re

from .history import AI_MARK
from .provenance import QUOTE
from .schema import SEVERITIES, Finding, Location, parse_findings

SHOW_SOURCES = 3  # source comments listed per rule
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# A finding's text names other findings by their id in its run ("root cause of f1", "see r2"); outside code
# spans these become REF markers, and render_refs turns them into the other finding's title, linked to its
# comment once the review is posted (watch.post_review).
_ID_IN_TEXT = re.compile(r"(?<![\w.`-])([fr]\d+)(?![\w-])")
REF = re.compile(r"\[\[ref:([\w.]+)\]\]")
FINDING_MARK = "<!-- lmreview: finding {} -->"  # in each inline comment, to find its URL after posting


def mark_refs(text: str, f: Finding, ids: set[str]) -> str:
    """`text` of finding `f` with its mentions of other findings (ids of the same run, outside `code`) as REF
    markers. Merged runs prefix ids with the run ("1.f2"): a mention means the finding of its own run."""
    run = f.id.rsplit(".", 1)[0] + "." if "." in f.id else ""
    parts = text.split("`")
    for i in range(0, len(parts), 2):  # even parts are outside code spans
        parts[i] = _ID_IN_TEXT.sub(lambda m: f"[[ref:{run + m[1]}]]" if run + m[1] in ids and run + m[1] != f.id
                                   else m[0], parts[i])
    return "`".join(parts)


def render_refs(text: str, titles: dict[str, str], urls: dict[str, str] | None = None) -> str:
    """REF markers as the findings' titles, linked to their comments when `urls` has them."""
    def one(m: re.Match) -> str:
        t = titles.get(m[1], m[1]).replace("[", "(").replace("]", ")")
        u = (urls or {}).get(m[1])
        return f"[{t}]({u})" if u else f"*{t}*"
    return REF.sub(one, text)


def commentable(diff: str) -> dict[tuple[str, str], dict[int, int]]:
    """The lines of a unified diff (`git diff -U3 base commit`) GitHub can comment on.

    Returns:
        {(path, "RIGHT" | "LEFT"): {line: hunk number}}: RIGHT lines are numbered in the new file
        (added and context lines), LEFT lines in the old one (deleted and context lines).
    """
    out: dict[tuple[str, str], dict[int, int]] = {}
    new = old = None
    path = old_path = ""
    hunk = 0
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            new = old = None
        elif line.startswith("--- "):
            old_path = line[6:] if line.startswith("--- a/") else ""
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else old_path  # a deleted file: its old path
        elif m := HUNK.match(line):
            old, new, hunk = int(m[1]), int(m[2]), hunk + 1
        elif new is None or line.startswith("\\"):
            continue
        elif line.startswith("+"):
            out.setdefault((path, "RIGHT"), {})[new] = hunk
            new += 1
        elif line.startswith("-"):
            out.setdefault((old_path or path, "LEFT"), {})[old] = hunk
            old += 1
        else:  # context
            out.setdefault((path, "RIGHT"), {})[new] = hunk
            out.setdefault((old_path or path, "LEFT"), {})[old] = hunk
            new += 1
            old += 1
    return out


def anchor(loc: Location, lines: dict[tuple[str, str], dict[int, int]]) -> dict | None:
    """Where on the diff an inline comment about `loc` goes: the commentable lines of its range (within
    one hunk, ending at its last commentable line), or None when none of it is in the diff."""
    if not loc.start:
        return None
    side = "LEFT" if loc.side == "old" else "RIGHT"
    m = lines.get((loc.path, side)) or {}
    hit = [n for n in range(loc.start, (loc.end or loc.start) + 1) if n in m]
    if not hit:
        return None
    end = hit[-1]
    start = min(n for n in hit if m[n] == m[end])
    a = {"path": loc.path, "line": end, "side": side}
    if start < end:
        a |= {"start_line": start, "start_side": side}
    return a


def rule_ref(rid: str, book_url: str | None) -> str:
    """A rule id, linked to its section of the published rulebook when there is one."""
    return f"[`{rid}`]({book_url}#{rid.lower()})" if book_url else f"`{rid}`"


def basis(f: Finding, book_url: str | None = None) -> str:
    """What a finding rests on, for the author: the team rules it follows, or the reviewer's own judgement.
    (Which agent raised it is not said: the main review is given the rules too, so it can raise a rule's
    finding, and the rule check only raises them.)"""
    rs = f.rules or ([f.rule] if f.rule else [])
    return ("team rule " + ", ".join(rule_ref(r, book_url) for r in rs)) if rs else "general review"


def _link(repo: str, commit: str, loc: Location) -> str:
    where = loc.path + (f":{loc.start}" + (f"-{loc.end}" if loc.end and loc.end != loc.start else "") if loc.start else "")
    frag = f"#L{loc.start}" + (f"-L{loc.end}" if loc.end and loc.end != loc.start else "") if loc.start else ""
    return f"[`{where}`](https://github.com/{repo}/blob/{commit}/{loc.path}{frag})"


def finding_text(f: Finding, rules: dict[str, dict], repo: str, commit: str, heading: str,
                 at: Location | None = None, ids: set[str] = frozenset(), book_url: str | None = None) -> str:
    """The markdown of one finding (an inline comment, or a section of the summary); `at`: the location the
    inline comment is on (every other location is linked); `ids`: the review's finding ids (see mark_refs)."""
    out = [f"{heading}**[{f.severity}] {no_mentions(f.title)}** · <sub>{basis(f, book_url)}</sub>", "",
           no_mentions(mark_refs(f.body, f, ids))]
    where = [l for l in f.locations if l.role != "related" and l is not at]
    if where and not at:  # a finding in the summary: where it is stays in view
        out += ["", "**Where:** " + ", ".join(_link(repo, commit, l) for l in where)]
    # the rest supports the finding: folded, so a long review stays short (the raw markdown, which an agent
    # reads, has all of it)
    more, parts = [], []
    if f.suggestion:
        more += ["", f"**Suggestion:** {no_mentions(mark_refs(f.suggestion, f, ids))}"]
        parts.append("suggestion")
    rids = f.rules or ([f.rule] if f.rule else [])
    for rid in rids:
        x = rules.get(rid)
        more += ["", f"**Team rule** {rule_ref(rid, book_url)}" + (f" applies when: {x.get('when') or x.get('rule', '')}" if x else "")]
        src = (x or {}).get("_sources") or []
        if src:
            more += ["", "Learned from these team review comments:"]
            more += [f"- [{s['repo'] + '#' if s.get('repo') else '#'}{s['pr']}]({s['url']}) · {s['author']}: "
                     f"\"{s['quote']}{'…' if len(s['quote']) >= QUOTE else ''}\"" for s in src[:SHOW_SOURCES]]
            if len(src) > SHOW_SOURCES:
                more.append(f"- and {len(src) - SHOW_SOURCES} more")
    if rids:
        parts.append("team rule")
    rel = [l for l in f.locations if l.role == "related"] + (where if at else [])
    if rel:
        more += ["", "**Other places:** " + ", ".join(_link(repo, commit, l) for l in rel)]
        parts.append("other places")
    if more:
        label = ", ".join(parts)
        out += ["", f"<details><summary>{label[0].upper() + label[1:]}</summary>", *more, "", "</details>"]
    return "\n".join(out)


INLINE = ("blocker", "major")  # each a thread (a line or file comment), as is every finding citing a team rule
# (its thread is where people answer the rule); the other minor/nit are one folded list in the summary
CODE = re.compile(r"(```[\s\S]*?(?:```|$)|`[^`\n]*`)")  # fenced blocks and code spans (captured: kept by split)
MENTION = re.compile(r"(?<![\w`/.-])@([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))\b")


def no_mentions(text: str) -> str:
    """`@name` as code, so a finding never notifies anyone (its text can echo what the PR's author wrote).
    Code blocks and code spans are left as they are: GitHub does not notify from them, and `@decorator`
    in code must stay code."""
    parts = CODE.split(text or "")
    return "".join(p if k % 2 else MENTION.sub(r"`@\1`", p) for k, p in enumerate(parts))


def build(r: dict, fs: list[Finding], diff: str, rules: dict[str, dict], repo: str, inline: bool = True,
          book_url: str | None = None) -> dict:
    """The review payload for a run `r` of review_pr with findings `fs`.

    Args:
        diff: `git diff -U3 <base> <commit>`, to tell which findings can be inline.
        rules: the rulebook's entries by id, to show the rules findings cite.
        inline: False puts every finding in the summary (when GitHub refuses the inline comments).
        book_url: the published page of the rulebook used (watch.publish_book), to link it and its rules.

    Returns:
        {"commit_id", "event": "COMMENT", "body", "comments": [{path, line, side, [start_line, start_side], body}],
         "refs": {finding id: title}}. Bodies hold REF markers: post_payload renders them, and "refs" is
        not sent to GitHub.
    """
    commit = r["commit"]
    if r.get("folded"):  # a follow-up made before 2026-11-30 set some apart; they are findings like the others
        fs = list(fs) + parse_findings(r["folded"])
    lines = commentable(diff) if inline else {}
    fs = sorted(fs, key=lambda f: SEVERITIES.index(f.severity))
    ids = {f.id for f in fs}
    comments, rest, small, on_file = [], [], [], []
    for k, f in enumerate(fs):  # "order": the threads are posted in this order (most severe first)
        p = f.primary()
        # every finding shown gets a thread: on its line of the diff (whatever its scope, when its place is
        # there), else as a comment on a file of the diff; only with no diff known does it go in the summary
        a = anchor(p, lines) if p and p.start else None
        home = None if a else file_for(f, lines)
        if f.severity not in INLINE and not (f.rules or f.rule):  # minor/nit without a team rule: folded list
            small.append(f)
        elif home:  # off the diff's lines: a comment on a file of the diff
            on_file.append({"order": k, "path": home, "subject_type": "file",
                            "body": AI_MARK + "\n" + FINDING_MARK.format(f.id) + "\n"
                            + finding_text(f, rules, repo, commit, "", None, ids, book_url)})
        elif a:
            comments.append(a | {"order": k, "body": AI_MARK + "\n" + FINDING_MARK.format(f.id) + "\n"
                                 + finding_text(f, rules, repo, commit, "", p, ids, book_url)})
        else:
            rest.append(f)
    # where the book came from is ours to know (local review files), not the author's; older runs had it in the label
    label = re.sub(r"\s*\(seeded from [^)]*\)", "", r.get("rules_label") or "") or "no rulebook"
    counts = ", ".join(f"{k} {s}" for s in SEVERITIES if (k := sum(f.severity == s for f in fs)))
    body = [AI_MARK, "## AI review", "",
            f"Commit `{commit[:10]}`, checked against the team rules of " + (f"[**{label}**]({book_url})" if book_url
                                                                         else f"**{label}**") + ".", ""]
    from .followup import progress_lines
    from .handoff import suspect
    why = suspect(r)
    if why:
        body += [f"> [!WARNING]\n> This PR may contain text aimed at the AI reviewer, so this review may have been "
                 f"steered and a maintainer should review it: {no_mentions(why)[:500]}", ""]
    body += progress_lines(r)
    if not fs:
        body.append("No new findings." if r.get("followup") else "No findings.")
    else:
        body.append(f"**{len(fs)} {'new ' if r.get('followup') else ''}findings**: {counts}."
                    + (f" {len(comments)} are inline comments on the diff." if comments else "")
                    + (f" {len(on_file)} not on a changed line are comments on a file of the diff." if on_file else ""))
        if rest:
            body += ["", "### Not tied to a line of the diff" if comments else "### Findings"]
            body += ["\n" + finding_text(f, rules, repo, commit, "", None, ids, book_url) for f in rest]
        if small:  # one folded list: its own thread (a comment on the most changed file) when the diff is known
            listed = [f"<details><summary>{len(small)} minor/nit findings</summary>", ""] \
                + ["\n" + finding_text(f, rules, repo, commit, "", None, ids, book_url) for f in small] + ["", "</details>"]
            top = most_changed(lines)
            if top:
                on_file.append({"order": len(fs), "path": top, "subject_type": "file", "body": "\n".join(
                    [AI_MARK] + [FINDING_MARK.format(f.id) for f in small] + listed)})
                body.append(f"\n{len(small)} minor/nit findings are one folded comment, to answer in its thread.")
            else:
                body += [""] + listed
    body += ["", "<sub>An AI review: it can be wrong, so reply on a comment that is, or resolve it. "
             + "Each finding says what it rests on: a team rule (learned from this team's past reviews) or "
               "general review (the reviewer's own judgement). "
             + f"Reviewer {r.get('reviewer', '')} · ${float(r.get('cost') or 0):.2f}</sub>"]
    return {"commit_id": commit, "event": "COMMENT", "body": "\n".join(body), "comments": comments,
            "file_comments": on_file, "refs": {f.id: f.title for f in fs}}


def file_for(f: Finding, lines: dict) -> str | None:
    """The file of the diff a finding that no changed line can carry is posted on (GitHub comments
    only on a PR's files): its own file, else the first other place it names, else the file the PR changes
    most. None when the diff is unknown (`lines` empty)."""
    files = changed_files(lines)
    if not files:
        return None
    for l in [f.primary()] + [x for x in f.locations if x is not f.primary()]:
        if l and l.path in files:
            return l.path
    return max(files, key=files.get)


def changed_files(lines: dict) -> dict[str, int]:
    """The diff's files (commentable's keys) with how many of their new-side lines can take a comment: a
    renamed file's old path is not a file GitHub takes a comment on. Old-side paths only when the diff has
    no new side (it only deletes)."""
    side = "RIGHT" if any(s == "RIGHT" for _, s in lines) else "LEFT"
    files: dict[str, int] = {}
    for (path, s), ls in lines.items():
        if s == side:
            files[path] = files.get(path, 0) + len(ls)
    return files


def most_changed(lines: dict) -> str | None:
    """The file the diff changes most; None when the diff is unknown."""
    files = changed_files(lines)
    return max(files, key=files.get) if files else None
