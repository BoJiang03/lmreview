"""Running LLM work in parallel: capped_map (paid jobs under a spending cap, with progress lines) and
ensemble (one randomized step several times at once, then merged)."""

from __future__ import annotations

import concurrent.futures as cf
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Generic, Iterable, Sequence, TypeVar

from .progress import dur, note

HEARTBEAT = 60.0  # seconds between "still running" lines while nothing finishes


def capped_map(fn: Callable[[object], tuple[object, float]], items: Iterable, workers: int,
               max_cost: float, label: Callable[[object], str] = str,
               show: Callable[[object], str] | None = None, est: float = 0.0,
               warm: bool = False) -> tuple[list, float]:
    """Run `fn(item) -> (result, cost)` over items, at most `workers` at a time.

    With `warm` (jobs that send the same prompt), the first job runs alone: its prompt is then in the
    LLM's prompt cache, and the others read it instead of each writing it again.

    No new job starts once the spent total, plus `est` (expected cost of one job) for each job still
    running, would reach `max_cost`; jobs already running finish. With `est` 0 the total can overshoot
    by up to `workers` jobs; with a fair `est`, by about the estimate's error. Failures are printed and skipped. Prints one line per
    finished job ([done/total], cost so far against the cap, ETA) and a heartbeat while jobs run.

    Returns:
        (results in completion order, total cost). `show(result)` -> text for the progress line.
    """
    items, spent, out = list(items), 0.0, []
    total, done_n, failed, t0 = len(items), 0, 0, time.time()
    if not total:
        return out, spent
    with cf.ThreadPoolExecutor(workers) as ex:
        running: dict = {}
        started: dict = {}
        while items or running:
            cap = 1 if warm and not (done_n or failed) else workers  # warm: the first job alone
            while items and len(running) < cap and spent + est * (len(running) + 1) <= max(max_cost, est) \
                    and spent < max_cost:
                it = items.pop(0)
                f = ex.submit(fn, it)
                running[f], started[f] = it, time.time()
            if not running:
                note(f"cost cap ${max_cost:.2f} reached; {len(items)} of {total} not run")
                break
            done, _ = cf.wait(running, timeout=HEARTBEAT, return_when=cf.FIRST_COMPLETED)
            if not done:
                ages = ", ".join(f"{label(it)} {dur(time.time() - started[f])}" for f, it in running.items())
                cap = f" of ${max_cost:.0f}" if max_cost != float("inf") else ""
                note(f"… running {len(running)} ({ages}); {len(items)} queued; ${spent:.2f}{cap}")
                continue
            for f in done:
                it = running.pop(f)
                took = time.time() - started.pop(f)
                done_n += 1
                left = total - done_n
                eta = (time.time() - t0) / done_n * left  # completions so far already reflect the parallelism
                tail = f"[{done_n}/{total}] ${spent:.2f}" + (f" of ${max_cost:.0f}" if max_cost != float("inf") else "") \
                    + (f", ~{dur(eta)} left" if left else "")
                try:
                    res, cost = f.result()
                    spent += cost
                    out.append(res)
                    tail = f"[{done_n}/{total}] ${spent:.2f}" + (f" of ${max_cost:.0f}" if max_cost != float("inf") else "") \
                    + (f", ~{dur(eta)} left" if left else "")
                    what = show(res) if show else res if isinstance(res, str) else "done"
                    note(f"{label(it)}: {what} (${cost:.2f}, {dur(took)}) {tail}")
                except Exception as e:  # keep going
                    failed += 1
                    note(f"{label(it)}: FAIL {type(e).__name__}: {e} {tail}")
    if failed:
        note(f"{failed} of {total} failed")
    return out, spent



# ---- ensemble ------------------------------------------------------------------------------------
# Run a randomized LLM step several times at once, then merge: a generic way to cut run-to-run noise.
#
# Used by the reviewer (-rc: the main review and the rule check, side by side) and by distill (n abstractions
# of the same groups, then a merge that picks the level the human comments support).

R = TypeVar("R")


class Ensemble(Generic[R]):
    """The outcome of ensemble().

    Attributes:
        result: the merged result; a single usable run when nothing was merged or the merge failed.
        runs: the runs that returned (failed ones raised and are not here).
        merge: the merge's own result, also when it was unusable and `result` fell back to a run
            (so its cost can still be counted); None if no merge ran or it raised.
        merged: whether `result` is the merge's.
    """

    def __init__(self, result: R, runs: list[R], merge: R | None = None, merged: bool = False) -> None:
        self.result, self.runs, self.merge, self.merged = result, runs, merge, merged


def ensemble(once: Callable[[], R], n: int, merge: Callable[[list[R]], R],
             ok: Callable[[R], bool] = lambda r: True, extra: Sequence[Callable[[], R]] = (),
             warm: bool = False) -> Ensemble[R]:
    """Call `once` n times in parallel and merge the usable results.

    A run that raises or is not `ok` is left out; a merge that raises or is not `ok` falls back to the
    first usable run, so one bad call never loses the good ones.

    Args:
        once: one run of the step (an LLM call and its parsing).
        n: how many runs; 1 = just `once()`, no merge (exceptions propagate as before).
        merge: combines >= 2 usable results into one (usually one more LLM call).
        ok: whether a result is usable (e.g. its output parsed).
        extra: other steps run alongside the n runs and merged with them (e.g. a rule check next to
            the reviews); their results come after the n runs' in `runs`.
        warm: the first run goes alone, the rest after it, so they read its prompt from the LLM's
            prompt cache instead of each writing it (for runs that send the same prompt).

    Returns:
        An Ensemble. With fewer than 2 usable runs nothing is merged: the result is the usable run, or
        the first returned run if none is usable.

    Raises:
        Exception: the first run's exception, when every run raised.
    """
    if n <= 1 and not extra:
        r = once()
        return Ensemble(r, [r])
    calls = [once] * max(n, 1) + list(extra)

    def safe(call: Callable[[], R]) -> R | Exception:
        try:
            return call()
        except Exception as e:  # one failed call must not sink the others
            return e

    first = [safe(calls[0])] if warm else []
    with ThreadPoolExecutor(len(calls)) as ex:
        out = first + list(ex.map(safe, calls[len(first):]))
    runs = [r for r in out if not isinstance(r, Exception)]
    if not runs:
        raise out[0]
    good = [r for r in runs if ok(r)]
    if len(good) <= 1:
        return Ensemble((good or runs)[0], runs)
    try:
        m = merge(good)
    except Exception:
        return Ensemble(good[0], runs)
    return Ensemble(m, runs, m, True) if ok(m) else Ensemble(good[0], runs, m)
