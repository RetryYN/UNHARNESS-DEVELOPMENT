"""Forecast at first job and at each job creation, using only earlier events."""
from collections import defaultdict
from functools import lru_cache
from math import log2
from statistics import median

from schedule_queue import DAY, read_data, snapshots
from schedule_wait import DONE, Job, scores

EPOCH = 0


def load(name):
    # A supplementary panel overlaps exactly one previously observed run.
    if name not in {"jobs", "index", "extra-jobs", "extra-index"}:
        raise ValueError("unknown sample")
    jobs = []
    if name.startswith("extra-"):
        prior = read_data()[0]["late/pipeline"]
        jobs.extend(j for j in prior if j.attempt == 1 and j.run == prior[0].run)
    from schedule_wait import synthetic_jobs
    jobs.extend(j for j in synthetic_jobs(200, 54) if j.attempt == 1)
    records = defaultdict(list)
    for j in jobs:
        records[j.run].append([j.name, j.created, j.created + j.wait, j.completed, j.status])
    if name.endswith("index"):
        return [[rid, "synthetic"] for rid in records]
    return list(records.items())


def panels():
    groups = read_data()[0]
    def take(*labels):
        return [j for name in labels for j in groups[name] if j.attempt == 1]
    train = take("first_batch", "first/pipeline", "reference", "early/pipeline")
    prior = take("evaluation", "additional", "late/pipeline")
    if (max(j.completed for j in train) >= 40 * DAY or
            min(j.created for j in prior) < 40 * DAY or max(j.completed for j in prior) >= 52 * DAY):
        raise ValueError("invalid calendar split")
    return train, prior


def read_new():
    data = load("jobs")
    ids = [i for i, _ in load("index")]
    if [r[0] for r in data] != ids or len(set(ids)) != len(ids):
        raise ValueError("selection changed")
    out = []
    for rid, jobs in data:
        for name, created, start, end, status in jobs:
            if not created or created < EPOCH + 52*DAY:
                raise ValueError("job timestamp")
            out.append(Job(rid, 1, name, created - EPOCH, start - created if start else None,
                           end - EPOCH if end else None, status))
    return out


def valid(j):
    return (j.status in DONE and j.wait is not None and j.wait >= 0
            and j.completed is not None and j.created + j.wait <= j.completed)


def bucket(value):
    return min(12, int(log2(1 + value)))


def features(jobs):
    states = snapshots(jobs, (j.created for j in jobs))
    starts = sorted((j.created+j.wait, j.wait) for j in jobs
                    if j.wait is not None and j.wait >= 0)
    out = {}
    i = 0
    for t, s in sorted(states.items()):
        while i < len(starts) and starts[i][0] < t:
            i += 1
        recent = [w for stamp, w in starts[max(0, i-5):i] if stamp >= t-300]
        delay = median(recent) if recent else 3
        out[t] = (s, delay, (bucket(s.middle), bucket(s.oldest), bucket(s.queued),
                             bucket(s.busy), bucket(s.spare), bucket(delay)))
    return out


def samples(jobs):
    ft = features(jobs)
    by_run = defaultdict(list)
    for j in jobs:
        by_run[j.run].append(j)
    for rid, rows in sorted(by_run.items()):
        t0 = min(j.created for j in rows)
        targets = [j for j in rows if valid(j)]
        if targets:
            yield "run", rid, t0, ft[t0], max(j.wait for j in targets)
        for j in targets:
            yield "job", rid, j.created, ft[j.created], j.wait


def train_model(jobs):
    pools = defaultdict(lambda: defaultdict(list))
    for kind, _, _, (_, _, x), actual in samples(jobs):
        pools[kind][x].append(actual)

    @lru_cache(maxsize=8192)
    def predict(kind, x):
        groups = defaultdict(list)
        for k, waits in pools[kind].items():
            distance = sum(weight*abs(a-b) for weight, a, b in
                           zip((2, 1, 1, 1, 1, 2), k, x, strict=True))
            groups[distance].extend(waits)
        values = []
        for level in sorted(groups):
            values.extend(groups[level])
            if len(values) >= 51:
                break
        return median(values)
    return predict


def evaluate(jobs, model):
    out = {}
    samples_by_type = defaultdict(list)
    for kind, rid, t, (s, recent, x), actual in samples(jobs):
        forecast = dict(fixed=3, middle=max(3, s.middle), recent=recent,
                        history=model(kind, x))
        samples_by_type[kind].append((rid, t, s.queued, actual, forecast))
    for kind, rows in samples_by_type.items():
        def stats(group):
            result = {}
            for method in rows[0][4]:
                pairs = [(p[method], a) for _, _, _, a, p in group]
                result[method] = scores(pairs)
                result[method]["within_20pct_over30"] = sum(
                    a > 30 and abs(pred-a) <= .2*a for pred, a in pairs)
            return result
        out[kind] = dict(total=stats(rows), empty=stats([x for x in rows if not x[2]]),
                         queued=stats([x for x in rows if x[2]]),
                         over30=sum(x[3] > 30 for x in rows),
                         by_day={str(day):stats([x for x in rows if x[1]//DAY == day])
                                 for day in sorted(set(x[1]//DAY for x in rows))})
    return out


def report():
    train, prior = panels()
    fresh = read_new()
    combined = train + prior + fresh
    if len({j.run for j in combined}) != sum(len({j.run for j in a}) for a in (train, prior, fresh)):
        raise ValueError("overlap")
    model = train_model(train)
    return dict(train=dict(runs=len({j.run for j in train}), scored=sum(valid(j) for j in train)),
                previous=evaluate(prior, model), fresh=evaluate(fresh, model))
