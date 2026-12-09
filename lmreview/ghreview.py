"""A review as GitHub shows one: a summary plus one inline comment per finding, posted in one call
(POST /repos/{owner}/{repo}/pulls/{n}/reviews, event COMMENT: it neither approves nor blocks).

GitHub accepts an inline comment only on a line of the PR's diff (a changed line or one of the three
context lines around it), and a multi-line comment only within one hunk. A finding whose primary place is
not in the diff (scope pr / file, or code outside the diff) goes into the summary instead.

Every body carries history.AI_MARK, so `lmreview sync` never takes these comments for a human's.
"""

from __future__ import annotations

import json
import pathlib
import re
import subprocess

from .history import AI_MARK
from .provenance import QUOTE
from .schema import SEVERITIES, Finding, Location

SHOW_SOURCES = 3  # source comments listed per rule
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
# A finding's text names other findings by their id in its run ("root cause of f1", "see r2"); outside code
# spans these become REF markers, and render_refs turns them into the other finding's title, linked to its
# comment once the review is posted (post_review).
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
    label = r.get("rules_label") or "no rulebook"  # where the book came from (rules_seed) is not the author's to know
    counts = ", ".join(f"{k} {s}" for s in SEVERITIES if (k := sum(f.severity == s for f in fs)))
    body = [AI_MARK, "## AI review", "",
            f"Commit `{commit[:10]}`, checked against the team rules of " + (f"[**{label}**]({book_url})" if book_url
                                                                         else f"**{label}**") + ".", ""]
    if layer := base_text(r):
        body += [layer, ""]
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
             + f"Reviewer {r.get('reviewer', '')} · ${float(r.get('cost') or 0):.2f}<br>"
             + f"This review is of commit `{commit[:10]}`; a new push gets a follow-up review. A maintainer "
               "can comment `/lmreview review` (or `/lmreview deep`) to ask for one now.</sub>"]
    return {"commit_id": commit, "event": "COMMENT", "body": "\n".join(body), "comments": comments,
            "file_comments": on_file, "refs": {f.id: f.title for f in fs}}


def base_text(r: dict) -> str:
    """One line on what a review covered when it is not the whole diff against the base branch (a stacked PR's
    own layer), or why a stacked-PR check fell back to the whole diff; "" otherwise."""
    bf, base = r.get("base_from") or {}, str(r.get("base") or "")[:10]
    how = " (found automatically: it is stacked on that PR)" if bf.get("auto") else ""
    if bf.get("kind") == "pr":
        return (f"Only this PR's own layer is reviewed: the changes since the head `{base}` of #{bf['pr']}{how}. "
                "The layers below it are reviewed on their own PRs.")
    if bf.get("kind") == "commit":
        return f"Only the changes since commit `{base}` are reviewed."
    if bf.get("note"):
        return f"The whole diff against the base branch is reviewed: {bf['note']}."
    return ""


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


# ---- posting --------------------------------------------------------------------------------------

POST_MARK = "<!-- lmreview-post: {} -->"  # in a posted summary: which saved review it is (post_review)
STATUS_CONTEXT = "lmreview"


def api(method: str, path: str, body: dict | None = None) -> subprocess.CompletedProcess:
    """One GitHub REST call through `gh api` (`body` sent as JSON)."""
    return subprocess.run(["gh", "api", "-X", method, path] + (["--input", "-"] if body is not None else []),
                          input=json.dumps(body) if body is not None else None, capture_output=True, text=True)


def set_status(repo: str, sha: str, state: str, description: str, url: str | None = None) -> bool:
    """The `lmreview` commit status of `sha` (shown with the PR's checks): state pending | success | error.
    Returns whether GitHub took it; a failure does not stop the review."""
    body = {"state": state, "context": STATUS_CONTEXT, "description": description[:140]}
    if url:
        body["target_url"] = url
    return api("POST", f"repos/{repo}/statuses/{sha}", body).returncode == 0


def posted_already(repo: str, n: int, mark: str) -> str | None:
    """The URL of a review on PR `n` whose summary holds `mark` (it was posted, but its record was not saved:
    the watcher stopped in between), else None."""
    p = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/pulls/{n}/reviews"], capture_output=True, text=True)
    if p.returncode:
        return None
    try:
        rs = json.loads(p.stdout.replace("][", ","))
    except ValueError:
        return None
    return next((r.get("html_url") for r in rs if mark in (r.get("body") or "")), None)


def post_review(repo: str, n: int, out: pathlib.Path, again: bool = False) -> tuple[str | None, str]:
    """Post <out>.ghreview.json as a review of PR `n`; if GitHub refuses its inline comments (a line not in
    the diff it computes, 422), post <out>.ghreview-flat.json (every finding in the summary) instead. The
    summary is marked with the saved review's name: a review already on the PR with that mark is not posted
    twice (`again`: post anyway, as `watch repost` does).

    Returns:
        (the review's URL or None, what went wrong).
    """
    mark = POST_MARK.format(out.name)
    if not again and (url := posted_already(repo, n, mark)):
        return url, "already posted"
    why = ""
    for name in (".ghreview.json", ".ghreview-flat.json"):
        payload = pathlib.Path(str(out) + name)
        if not payload.exists():
            why = f"{payload.name} missing"
            continue
        payload = json.loads(payload.read_text())
        payload["body"] = payload["body"].replace(AI_MARK, AI_MARK + "\n" + mark, 1)
        r, why = post_payload(repo, n, payload)
        if r:
            return r.get("html_url"), why
    return None, why


def post_payload(repo: str, n: int, payload: dict) -> tuple[dict | None, str]:
    """Post a ghreview.build payload as one review whose threads (line comments and comments on a file)
    come in the payload's "order", most severe first: a pending review, its threads added one by one
    (GraphQL addPullRequestReviewThread takes both kinds), then submitted with the summary, so GitHub sends
    one notification. A thread GitHub refuses goes in the summary. Mentions of other findings first read
    as their titles; once GitHub has given the comments their URLs, the texts that mention one are edited
    to link to it (a finding in the summary: to the review).

    Returns:
        (GitHub's review object or None, what went wrong).
    """
    titles = payload.get("refs") or {}
    threads = sorted(payload.get("comments", []) + (payload.get("file_comments") or []), key=lambda c: c.get("order", 0))
    def open_pending() -> subprocess.CompletedProcess:
        return subprocess.run(["gh", "api", "-X", "POST", f"repos/{repo}/pulls/{n}/reviews", "--input", "-"],
                              input=json.dumps({"commit_id": payload["commit_id"]}), capture_output=True, text=True)
    p = open_pending()
    if p.returncode and _drop_stale_pending(repo, n):  # GitHub allows one pending review: one we left behind
        p = open_pending()
    if p.returncode:
        return None, "could not open a pending review: " + (p.stderr or p.stdout).strip()[:300]
    pending = json.loads(p.stdout)
    lost = []
    for c in threads:
        body = render_refs(c["body"], titles)
        if c.get("subject_type") == "file":
            where = {"path": c["path"], "subjectType": "FILE"}
        else:
            where = {"path": c["path"], "line": c["line"], "side": c.get("side", "RIGHT"),
                     **({"startLine": c["start_line"], "startSide": c.get("start_side", "RIGHT")}
                        if c.get("start_line") else {})}
        d = _graphql(ADD_THREAD, {"input": {"pullRequestReviewId": pending["node_id"], "body": body, **where}})
        if not ((d or {}).get("addPullRequestReviewThread") or {}).get("thread"):  # GitHub can answer a null thread
            at = f"`{c['path']}" + (f":{c['line']}" if c.get("line") else "") + "`"
            lost.append(f"{c['body']}\n\n**Where:** {at}")  # a line comment's text does not repeat its place
    body = payload["body"] + ("\n\n### Not posted as a thread\n\n" + "\n\n".join(lost) if lost else "")
    s = subprocess.run(["gh", "api", "-X", "POST", f"repos/{repo}/pulls/{n}/reviews/{pending['id']}/events",
                        "--input", "-"], input=json.dumps({"event": "COMMENT", "body": render_refs(body, titles)}),
                       capture_output=True, text=True)
    if s.returncode:  # GitHub can fail the call (a timeout on a large review) and still submit it: look first
        g = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{n}/reviews/{pending['id']}"], capture_output=True, text=True)
        got = json.loads(g.stdout) if g.returncode == 0 else {}
        if got.get("state") not in (None, "PENDING"):
            s = subprocess.CompletedProcess(s.args, 0, g.stdout, "")
        else:
            subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{repo}/pulls/{n}/reviews/{pending['id']}"],
                           capture_output=True)
            return None, "could not submit the review: " + (s.stderr or s.stdout).strip()[:300]
    review = json.loads(s.stdout)
    note = f"{len(lost)} threads GitHub refused are in the summary" if lost else ""
    texts = [body] + [c["body"] for c in threads]
    if not any(REF.search(t) for t in texts):
        return review, note
    q = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/pulls/{n}/reviews/{review['id']}/comments"],
                       capture_output=True, text=True)
    posted = json.loads(q.stdout) if q.returncode == 0 else []
    urls = {fid: review.get("html_url") for fid in titles}  # in the summary unless found in a thread below
    by_id = {}
    for c in posted:
        m = re.search(FINDING_MARK.format(r"([\w.]+)"), c.get("body") or "")
        if m:
            urls[m[1]] = c["html_url"]
            by_id[m[1]] = c
    bad = 0
    for c in threads:
        m = re.search(FINDING_MARK.format(r"([\w.]+)"), c["body"])
        if m and REF.search(c["body"]) and m[1] in by_id:
            bad += subprocess.run(["gh", "api", "-X", "PATCH", f"repos/{repo}/pulls/comments/{by_id[m[1]]['id']}",
                                   "-f", f"body={render_refs(c['body'], titles, urls)}"], capture_output=True).returncode != 0
    if REF.search(body):
        bad += subprocess.run(["gh", "api", "-X", "PUT", f"repos/{repo}/pulls/{n}/reviews/{review['id']}",
                               "-f", f"body={render_refs(body, titles, urls)}"], capture_output=True).returncode != 0
    return review, "; ".join(x for x in (note, f"{bad} links to other findings not added" if bad else "") if x)


ADD_THREAD = """mutation($input: AddPullRequestReviewThreadInput!) {
  addPullRequestReviewThread(input: $input) { thread { id } } }"""


def _drop_stale_pending(repo: str, n: int) -> bool:
    """Delete a pending review we left on PR `n` (a post stopped between opening and submitting it):
    pending reviews are seen only by their author, so one with no summary whose comments are all ours.
    A draft the account's person writes by hand has their text in it and is never touched.

    Returns:
        whether one was deleted.
    """
    p = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/pulls/{n}/reviews"], capture_output=True, text=True)
    for r in json.loads(p.stdout or "[]") if p.returncode == 0 else []:
        if r.get("state") != "PENDING" or (r.get("body") or "").strip():
            continue
        q = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/pulls/{n}/reviews/{r['id']}/comments"],
                           capture_output=True, text=True)
        cs = json.loads(q.stdout or "[]") if q.returncode == 0 else None
        if cs is not None and all(AI_MARK in (c.get("body") or "") for c in cs):
            return subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{repo}/pulls/{n}/reviews/{r['id']}"],
                                  capture_output=True).returncode == 0
    return False


def _graphql(query: str, variables: dict) -> dict | None:
    """One GraphQL call (no retry: a mutation retried could post twice). Its data, or None on any error."""
    p = subprocess.run(["gh", "api", "graphql", "--input", "-"], input=json.dumps({"query": query, "variables": variables}),
                       capture_output=True, text=True)
    if p.returncode:
        return None
    out = json.loads(p.stdout or "{}")
    return None if out.get("errors") else out.get("data")


RETRACTED = "*This AI review was retracted.*"


def retract(repo: str, n: int, review_id: int | None = None) -> str:
    """Take back the AI reviews on PR `n` (or just `review_id`). GitHub does not delete a submitted review, so:
    delete its inline comments, replace its summary with one line, and minimize it as outdated. Only
    reviews carrying history.AI_MARK are touched."""
    api = lambda *a: subprocess.run(["gh", "api", *a], capture_output=True, text=True)  # noqa: E731
    p = api("--paginate", f"repos/{repo}/pulls/{n}/reviews")
    if p.returncode:
        raise RuntimeError(p.stderr.strip())
    reviews = [r for r in json.loads(p.stdout) if AI_MARK in (r.get("body") or "")
               and (review_id is None or r["id"] == review_id) and RETRACTED not in r["body"]]
    if not reviews:
        return f"#{n}: no AI review to retract"
    comments = json.loads(api("--paginate", f"repos/{repo}/pulls/{n}/comments").stdout or "[]")
    out = []
    for r in reviews:
        mine = [c for c in comments if AI_MARK in (c.get("body") or "") and c.get("pull_request_review_id") == r["id"]]
        bad = [c["id"] for c in mine if api("-X", "DELETE", f"repos/{repo}/pulls/comments/{c['id']}").returncode]
        api("-X", "PUT", f"repos/{repo}/pulls/{n}/reviews/{r['id']}", "-f", f"body={AI_MARK}\n{RETRACTED}")
        m = api("graphql", "-f", "query=mutation($id: ID!) { minimizeComment(input: {subjectId: $id, classifier: OUTDATED}) "
                "{ minimizedComment { isMinimized } } }", "-f", f"id={r['node_id']}")
        out.append(f"#{n} review {r['id']}: {len(mine) - len(bad)}/{len(mine)} inline comments deleted, summary replaced, "
                   + ("minimized" if m.returncode == 0 else f"not minimized ({m.stderr.strip()[:100]})"))
    return "\n".join(out)
