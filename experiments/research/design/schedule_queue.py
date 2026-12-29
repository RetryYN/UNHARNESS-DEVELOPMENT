"""Offline event replay for synthetic. Ties at the forecast second are still unknown."""
from collections import Counter, defaultdict, deque
from statistics import mean, median
from typing import NamedTuple

from schedule_wait import DONE, Job, read_sample, recent_estimates, scores

DAY = 86400
DEC = 30 * DAY
REVIEWED = frozenset()


def read_data(earlier=False):
    from schedule_wait import synthetic_jobs
    groups = read_sample()
    days = {"first/pipeline": 9, "early/pipeline": 33, "late/pipeline": 51}
    for i, (key, day) in enumerate(days.items(), 1):
        groups[key] = synthetic_jobs(100 + 10 * i, day - int(earlier))
    marks = {j.run: (j.completed + 4, None) for group in groups.values() for j in group
             if j.attempt == 1 and j.name == "pipeline"}
    fresh = {j.run for name, group in groups.items() if "/" in name for j in group}
    return groups, marks, fresh


class State(NamedTuple):
    queued: int
    oldest: int
    middle: float
    busy: int
    spare: int  # empirical high-water mark minus active jobs, not provider capacity


def snapshots(jobs, times):
    """Replay creation/start/end *events*, without filtering on future outcomes."""
    changes = defaultdict(list)
    for j in jobs:
        changes[j.created].append((0, j))
        if j.wait is not None and j.wait >= 0:
            changes[j.created + j.wait].append((1, j))
        if j.completed is not None:
            changes[max(j.created, j.completed)].append((2, j))
    requested = set(times)
    result, waiting, active, peaks = {}, set(), set(), deque()
    for t in sorted(requested | changes.keys()):
        # Include the state that held at the left end of the window.
        while peaks and peaks[0][0] < t - 3600:
            peaks.popleft()
        if t in requested:
            ages = [t - j.created for j in waiting]
            high = max(len(active), peaks[0][1] if peaks else 0)
            result[t] = State(len(ages), max(ages, default=0), median(ages) if ages else 0,
                              len(active), high - len(active))
        if t not in changes:
            continue
        previous = len(active)
        for event, j in sorted(changes[t], key=lambda item: item[0]):
            if event == 0:
                waiting.add(j)
            elif event == 1 and j in waiting:
                waiting.remove(j)
                active.add(j)
            elif event == 2:
                waiting.discard(j)
                active.discard(j)
        # Last instant at which the previous concurrency was observed.
        while peaks and peaks[-1][1] <= previous:
            peaks.pop()
        peaks.append((t, previous))
    return result


def estimates(state):
    q, age, mid, busy, spare = state

    def adjusted(free):
        return round(max(3, age * q / max(1, q + free)), 3)

    return dict(fixed=3, count=3 * (1 + q), oldest=max(3, age), middle=max(3, mid),
                slots=adjusted(spare), slots20=adjusted(max(0, 20 - busy)))


def wait_rows(jobs):
    first = [j for j in jobs if j.attempt == 1]
    targets = [j for j in first if j.status in DONE and j.wait is not None and
               j.wait >= 0 and j.created + j.wait <= j.completed]
    past = recent_estimates(targets)
    states = snapshots(first, (j.created for j in targets))
    return [(j, states[j.created], dict(recent=past[j], **estimates(states[j.created])))
            for j in targets]


def summarize(rows):
    daily = defaultdict(list)
    for j, state, pred in rows:
        daily[j.created // DAY].append((j, pred))
    result = {}
    for name in rows[0][2]:
        stats = scores([(pred[name], j.wait) for j, _, pred in rows])
        diffs = [mean(abs(p[name] - j.wait) - abs(p["recent"] - j.wait)
                      for j, p in subset) for subset in daily.values()]
        stats.update(days_better=sum(d < 0 for d in diffs), days_equal=diffs.count(0),
                     days_worse=sum(d > 0 for d in diffs), day_delta=round(mean(diffs), 3))
        result[name] = stats
    result["queue"] = dict(visible=sum(s.queued > 0 for _, s, _ in rows),
                           peak=max(s.busy for _, s, _ in rows),
                           max_queue=max(s.queued for _, s, _ in rows),
                           missed_empty=sum(not s.queued and j.wait > 30 for j, s, _ in rows))
    return result


def report(groups):
    panels = {key: wait_rows(js) for key, js in groups.items()
              if "/" in key or key in ("additional", "other", "first_batch", "first_other")}
    new = [row for k, rows in panels.items() if "/" in k for row in rows]
    panels["new"] = new
    if any(j.created >= DEC for j, _, _ in new):
        panels["without_day18"] = [r for r in new if (r[0].created - DEC) // DAY != 17]
        panels["without_reviewed"] = [
            row for k, jobs in groups.items() if "/" in k
            for row in wait_rows([j for j in jobs if j.run not in REVIEWED])
        ]
    panels["previous"] = [row for k, rows in panels.items() if k in
                          ("additional", "other", "first_batch", "first_other") for row in rows]
    result = {k: summarize(rows) for k, rows in panels.items() if rows}
    result["initial_outcomes"] = Counter(j.status for k, js in groups.items()
                                         for j in js if "/" in k and j.attempt == 1)
    return result
