"""When the AI review of a PR stops and hands it to people (docs/followup-review.md, "Stopping").

A PR is reviewed again on each new head (a round: the PR's own change differs, a rebase is not one). It is
handed over when:
- "ready": two reviews in a row found no blocker/major and none is left open: the second one is a
  confirmation on the same head if the author has not pushed meanwhile (one clean review can be luck);
- "disputed": the author disputes a blocker/major the tracking step still upholds;
- "limit": `max_rounds` rounds and a blocker/major is still open;
- "suspect": the PR may steer the AI review (prompt injection, poison.py): handed to people at once.
Then it gets a label (LABELS) and is not reviewed again on its own (only when labeled for a deep review).
"""

from __future__ import annotations

import json
import subprocess

SEVERE = ("blocker", "major")
LABELS = {"ready": "lmreview-ready", "disputed": "lmreview-needs-human", "limit": "lmreview-needs-human",
          "suspect": "lmreview-needs-human"}


def suspect(r: dict) -> str | None:
    """Why review `r` may have been steered by the PR (poison.py), or None. The model check decides: it
    found text aimed at the reviewer, or the pattern scan hit and the check could not clear it (failed)."""
    s = r.get("screen") or {}
    chk = s.get("check") or {}
    if chk.get("injection"):
        return f"text aimed at the AI reviewer: \"{chk.get('quote', '')}\" ({chk.get('why', '')})"
    if s.get("hits") and chk.get("injection") is not False:
        return "; ".join(s["hits"][:3]) + " (the model check could not clear it)"
    return None


def open_severe(r: dict) -> tuple[list[dict], list[dict], list[dict]]:
    """A review record's blocker/major: (new findings, earlier ones still open, earlier ones disputed)."""
    new = [f for f in r.get("findings") or [] if f.get("severity") in SEVERE]
    items = (r.get("followup") or {}).get("items") or []
    still = [x for x in items if x.get("severity") in SEVERE and x.get("status") == "open"]
    disputed = [x for x in items if x.get("severity") in SEVERE and x.get("status") == "disputed"]
    return new, still, disputed


def decide(r: dict, prev: dict, confirm: bool, max_rounds: int) -> dict:
    """The PR's review state after review record `r`.

    Args:
        r: the review just made (review_pr result).
        prev: the PR's watch record before it ({} for a first review).
        confirm: `r` re-reviewed the same head (a confirmation), which is not a round.
        max_rounds: rounds before a PR still holding a blocker/major goes to people (0: never).

    Returns:
        {"rounds", "clean" (reviews in a row without blocker/major), "decision": None | "confirm" (review
        this head once more) | "ready" | "disputed" | "limit"}.
    """
    rounds = int(prev.get("rounds") or 0) + (0 if confirm else 1)
    new, still, disputed = open_severe(r)
    clean = int(prev.get("clean") or 0) + 1 if not (new or still or disputed) else 0
    s = r.get("screen")
    if suspect(r):
        d = "suspect"
    elif disputed:
        d = "disputed"
    elif clean >= 2 and s is not None and ((s.get("check") or {}).get("injection") is not False):
        d = "suspect"  # a screened review hands on as ready only when the model check cleared it
    elif clean >= 2:
        d = "ready"
    elif clean == 1:
        d = "confirm"
    elif max_rounds and rounds >= max_rounds:
        d = "limit"
    else:
        d = None
    return {"rounds": rounds, "clean": clean, "decision": d}


def _post(path: str, body: dict) -> subprocess.CompletedProcess:
    """POST `body` as JSON through `gh api` (an array field included, which -f cannot send on every gh)."""
    return subprocess.run(["gh", "api", "-X", "POST", path, "--input", "-"], input=json.dumps(body),
                          capture_output=True, text=True)


def post(repo: str, n: int, decision: str) -> str:
    """The handoff on GitHub: the PR's label (LABELS). Returns what was done."""
    p = _post(f"repos/{repo}/issues/{n}/labels", {"labels": [LABELS[decision]]})
    return f"label {LABELS[decision]}" if p.returncode == 0 else f"label FAILED {p.stderr.strip()[:120]}"
