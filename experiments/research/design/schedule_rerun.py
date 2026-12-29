"""Predict aggregate recovery conditional on a retry. Never submits a retry."""
from collections import Counter, defaultdict
from functools import lru_cache
from math import exp, log1p
from statistics import mean, median
from typing import NamedTuple

from schedule_queue import DAY, DEC, REVIEWED, read_data, snapshots
from schedule_wait import AGGREGATE, DONE

PILOT = frozenset()
MODELS = ("initial", "elapsed", "queue", "slots")


class Retry(NamedTuple):
    run: int
    at: int
    end: int
    success: bool
    local: bool
    interrupted: bool
    rules: tuple
    features: tuple


def first_only(jobs, at, state):
    """Features at a post-failure decision. No second-attempt information."""
    if any(j.attempt != 1 or j.completed >= at for j in jobs):
        raise ValueError("first attempt was not closed before forecast")
    aggregate, = [j for j in jobs if j.name == AGGREGATE]
    failed = [j for j in jobs if j.status == "failure" and j.name != AGGREGATE]
    single = len(failed) == 1
    win = single and failed[0].name.startswith("pipeline-windows")
    linux = single and failed[0].name == "pipeline-linux"
    duration = max((j.completed - j.created - j.wait for j in failed), default=0)
    lag = aggregate.completed - max((j.completed for j in failed), default=aggregate.completed)
    long_linux = linux and duration >= 600
    rules = win, win or long_linux, (win and duration < 1440) or long_linux
    base = (1, int(win), int(linux), int(not single), min(duration / 1200, 2),
            min(lag / 600, 2))
    timed = base + (log1p(at - aggregate.completed) / 6,)
    queue = timed + (log1p(state.queued), log1p(state.oldest) / 4)
    slots = queue + (state.busy / 10, state.spare / 10)
    return rules, (base, timed, queue, slots)


def trials(groups, marks, offset=0):
    initial, second = defaultdict(list), defaultdict(list)
    panel = []
    for key, jobs in groups.items():
        for j in jobs:
            if j.attempt == 1:
                initial[j.run].append(j)
                # Include the regular first-attempt panels only, never the
                # panels sampled specifically for having reruns.
                if key not in ("reruns", "retry_only", "other", "first_other") and "checks" not in key:
                    panel.append(j)
            elif j.attempt == 2:
                second[j.run].append(j)
    selected = {}
    for run, (start, _) in marks.items():
        first, = [j for j in initial[run] if j.name == AGGREGATE]
        latest, = [j for j in second[run] if j.name == AGGREGATE]
        if first.status != "failure" or latest.status not in DONE:
            continue
        if not first.completed < start <= latest.created <= latest.completed:
            raise ValueError("attempt times out of order")
        selected[run] = (max(start - offset, first.completed + 1), latest)
    states = snapshots(panel, (at for at, _ in selected.values()))
    result = []
    for run, (at, latest) in selected.items():
        rules, features = first_only(initial[run], at, states[at])
        failed = {j.name for j in initial[run] if j.name != AGGREGATE and j.status == "failure"}
        passed = {j.name for j in second[run] if j.status == "success" and j.wait >= 0
                  and marks[run][0] <= j.created <= j.created + j.wait <= j.completed}
        result.append(Retry(run, at, latest.completed, latest.status == "success",
                            bool(failed) and failed <= passed,
                            any(j.status == "cancelled" for j in second[run]), rules, features))
    return sorted(result, key=lambda r: (r.at, r.run))


def probability(weights, row):
    return 1 / (1 + exp(-sum(w * x for w, x in zip(weights, row, strict=True))))


@lru_cache(maxsize=256)
def fit(data, width):
    """Batch gradient descent, L2=1 including intercept. Empty history gives 0.5."""
    weights = [0.0] * width
    step = 1 / (1 + sum(x*x for row, _ in data for x in row) / 4)
    for _ in range(400):
        gradient = weights.copy()
        for row, success in data:
            delta = probability(weights, row) - success
            for i, x in enumerate(row):
                gradient[i] += delta * x
        if max(map(abs, gradient)) < 1e-6:
            break
        weights = [w - step * g for w, g in zip(weights, gradient)]
    return tuple(weights)


def forecast(rows):
    """Freeze weights at 00:00 UTC. Only prior days' confirmed aggregates train."""
    results = {}
    for r in rows:
        start = r.at // DAY * DAY
        history = [h for h in rows if h.end < start]
        preds = dict(always=1, windows=int(r.rules[0]), linux=int(r.rules[1]),
                     capped=int(r.rules[2]))
        for i, name in enumerate(MODELS):
            data = tuple((h.features[i], h.success) for h in history)
            preds[name] = probability(fit(data, len(r.features[i])), r.features[i])
        results[r.run] = preds
    return results


def performance(rows, forecasts, name):
    pairs = [(forecasts[r.run][name], r.success) for r in rows]
    correct = sum((p > .5) == y for p, y in pairs)
    false = sum(p > .5 and not y for p, y in pairs)
    missed = sum(p <= .5 and y for p, y in pairs)
    return dict(n=len(pairs), recovered=sum(y for _, y in pairs), hits=correct,
                false_recovery=false, missed=missed,
                brier=round(mean((p - y)**2 for p, y in pairs), 4))


def copied_start(jobs, at):
    """Only compare timestamps on rows created before the five-second cutoff."""
    first = {(j.name, j.created + j.wait) for j in jobs if j.attempt == 1 and j.wait is not None}
    return any(j.attempt == 2 and at <= j.created < at + 5 and j.wait is not None
               and j.created + j.wait < at and (j.name, j.created + j.wait) in first
               for j in jobs)


def follow_up(groups, marks, fresh, *, earlier=False, evidence=()):
    """Post-start diagnostic. Never use job results/logs to classify the retry mode."""
    support = {i: flag for i, head, blob, flag, job, errors in evidence}
    reasons = {i: errors for i, head, blob, flag, job, errors in evidence}
    per_run = defaultdict(list)
    for js in groups.values():
        for j in js:
            per_run[j.run].append(j)
    rows = [r for r in trials(groups, marks) if r.end > r.at + 5]
    copies = {r.run for r in rows if copied_start(per_run[r.run], r.at)}
    if copies != set(support):
        raise ValueError("workflow version evidence missing or unexpected")
    forecasts = {}
    for r in rows:
        reused = r.run in copies
        forecasts[r.run] = dict(windows=int(r.rules[0]), capped=int(r.rules[2]),
                                reject_all_reuse=int(r.rules[2] and not reused),
                                version=int(r.rules[2] and (not reused or support[r.run])))
    subsets = {"new": [r for r in rows if r.run in fresh - REVIEWED]}
    if not earlier:
        subsets["previous"] = [r for r in rows if r.run not in fresh]
    results = {}
    for key, subset in subsets.items():
        stats = {name: performance(subset, forecasts, name) for name in forecasts[subset[0].run]}
        reused = [r for r in subset if r.run in copies]
        local_only = [r for r in subset if r.local and not r.success]
        stats["reused"] = {}
        for flag in (False, True):
            matching = [r for r in reused if support[r.run] == flag]
            stats["reused"][str(flag)] = [len(matching), sum(r.success for r in matching)]
        stats["local_only"] = len(local_only)
        stats["binding_mismatch"] = sum("attempt_binding_mismatch" in reasons.get(r.run, [])
                                        for r in local_only)
        stats["other_failure"] = sum(any(j.attempt == 2 and j.status == "failure"
                                         and j.name != AGGREGATE for j in per_run[r.run])
                                     for r in local_only)
        results[key] = stats
    panel_failures = {j.run for k, js in groups.items() if "/" in k for j in js
                      if j.attempt == 1 and j.name == AGGREGATE and j.status == "failure"}
    results["panel"] = dict(failures=len(panel_failures), repeated=len(panel_failures & fresh))
    return results


def report(groups, marks, fresh):
    rows = trials(groups, marks)
    pred = forecast(rows)
    panels = {"new": [r for r in rows if r.run in fresh],
              "unseen": [r for r in rows if r.run in fresh - REVIEWED],
              "reference": [r for r in rows if r.run not in fresh and
                             r.run in {j.run for key in ("additional", "reruns", "first_batch")
                                       for j in groups[key]}]}
    unseen = panels["unseen"]
    panels.update(no_cancel=[r for r in unseen if not r.interrupted],
                  nov=[r for r in unseen if r.at < DEC],
                  early=[r for r in unseen if DEC <= r.at < DEC + 10*DAY],
                  late=[r for r in unseen if r.at >= DEC + 10*DAY])
    results = {}
    for key, subset in panels.items():
        results[key] = {name: performance(subset, pred, name) for name in pred[rows[0].run]}
        results[key]["events"] = dict(local=sum(r.local for r in subset),
                                      local_only=sum(r.local and not r.success for r in subset),
                                      interrupted=sum(r.interrupted for r in subset),
                                      visible_queue=sum(r.features[-1][-4] > 0 for r in subset),
                                      visible_busy=sum(r.features[-1][-2] > 0 for r in subset),
                                      positive_spare=sum(r.features[-1][-1] > 0 for r in subset))
    results["timing"] = {}
    for offset in (0, 30, 120, 300):
        shifted = trials(groups, marks, offset) if offset else rows
        trial_pred = forecast(shifted) if offset else pred
        sample = [r for r in shifted if r.run in fresh - REVIEWED]
        results["timing"][offset] = dict(
            **performance(sample, trial_pred, "slots"),
            clamped=sum(marks[r.run][0] - r.at < offset for r in sample),
            flips=sum((pred[r.run]["slots"] > .5) != (trial_pred[r.run]["slots"] > .5)
                      for r in sample))
    for key, ids in (("all", set(marks)), ("new", fresh)):
        first_end = {j.run:j.completed for js in groups.values() for j in js if
                     j.run in ids and j.attempt == 1 and j.name == AGGREGATE}
        lag = [marks[i][0] - t for i, t in first_end.items()]
        jobs = [j for js in groups.values() for j in js if j.run in ids and j.attempt == 2]
        gap = [min(j.created for j in jobs if j.run == i) - marks[i][0] for i in ids]
        invalid = [j for j in jobs if j.status in DONE and
                   (j.wait < 0 or j.created+j.wait > j.completed)]
        results["clock_"+key] = dict(lag_s=[min(lag), median(lag), max(lag)], first_created=Counter(gap),
                                     invalid=len(invalid), affected=len({j.run for j in invalid}))
    results["pilot"] = {r.run: dict(actual=r.success, local=r.local, estimates=pred[r.run])
                        for r in rows if r.run in PILOT}
    results["after_start"] = follow_up(groups, marks, fresh)
    return results
