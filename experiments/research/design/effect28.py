"""Offline response-time experiment. No benchmark on import or during tests."""
import random
from statistics import mean
from time import perf_counter_ns, sleep

DELAY = {"steady": (0, 0), "rise": (0, 5), "fall": (5, 0)}
TASKS = ("index", "timer", "placebo")
METHODS = ("before", "switch")


def schedule():
    rng = random.Random(2801)
    for i in range(64):
        yield ["index", "steady", i, "ref", rng.randrange(2)]
    for mode in DELAY:
        for i in range(32):
            for task in rng.sample(TASKS, 3):
                for method in rng.sample(METHODS, 2):
                    first = int(i >= 16) if method == "before" else rng.randrange(2)
                    yield [task, mode, i, method, first]


def arms(method, first):
    return first, first if method == "before" else 1 - first


def measure():
    goods = [(i, 100 + i % 53) for i in range(8192)]
    index = dict(goods)
    keys = tuple(range(64, 8192, 512))
    expected = tuple(index[k] for k in keys)

    def request(task, new, wait):
        start = perf_counter_ns()
        sleep((wait + (3 if task == "timer" and not new else 1)) / 1000)
        if task == "index" and not new:
            values = tuple(v for k in keys for i, v in goods if i == k)
        else:
            values = tuple(index[k] for k in keys)
        elapsed = perf_counter_ns() - start
        if values != expected:
            raise ValueError("price mismatch")
        return elapsed

    data = []
    for meta in schedule():
        task, mode, block, method, first = meta
        wait = DELAY[mode][block >= 16]
        data.append(meta + [request(task, arm, wait) for arm in arms(method, first)])
    return data


def score(rows):
    if [row[:5] for row in rows] != list(schedule()):
        raise ValueError("missing or changed allocation")
    groups = {}
    for task, mode, _, method, first, left, right in rows:
        if min(left, right) <= 0:
            raise ValueError("invalid duration")
        key = (task, mode, method)
        old_new = groups.setdefault(key, ([], []))
        for arm, t in zip(arms(method, first), (left, right)):
            old_new[arm].append(t)

    def effect(task, mode, method):
        old, new = groups[task, mode, method]
        return (mean(old) - mean(new)) / 1e6

    targets = {"index": effect("index", "steady", "ref"), "timer": 2, "placebo": 0}
    result = {}
    for task in TASKS:
        for mode in DELAY:
            estimates = {m: effect(task, mode, m) for m in METHODS}
            result[task + "/" + mode] = {"target": targets[task], **estimates}
    summary = {}
    for method in METHODS:
        metrics = {"within20": 0, "placebo_ok": 0, "decision_ok": 0}
        errors = []
        for key, row in result.items():
            target = row["target"]
            error = abs(row[method] - target)
            errors.append(error)
            if key.startswith("placebo/"):
                metrics["placebo_ok"] += error <= 0.2
            elif target > 0:
                metrics["within20"] += error <= 0.2 * target
            metrics["decision_ok"] += (target > 0.2) == (row[method] > 0.2)
        summary[method] = {**metrics, "mae": mean(errors)}
    s = summary["switch"]
    candidate = (s["within20"] >= 5 and s["placebo_ok"] == 3
                 and s["mae"] < summary["before"]["mae"])
    return {**result, "summary": summary, "candidate": candidate}
