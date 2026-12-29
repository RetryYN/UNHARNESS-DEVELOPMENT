"""86. Local process CPU time in ns for one adapter run, including its multiplier.

From repository root, in a fresh output directory, keep forecast immutable before observe:
    export PYTHONPATH=experiments/research/design:experiments/research/lean45/minimum:experiments/research/lean45/order
    x=experiments/research/simulation/accept86/cpu86.py
    python3 -BS "$x" forecast > cpu-pred.json
    sha256sum "$x" cpu-pred.json
    python3 -BS "$x" observe > cpu-obs.json
    python3 -BS "$x" score cpu-pred.json cpu-obs.json

Same A-H fixtures, exact reference outputs and process timer as lean45/order.
New counts only, known widths, interpolation on this host. No CI, I/O or wall
time inference. One separate untimed warmup per width. Exclude fixture creation,
comparison, and disposal of the result. Disable cyclic GC for these acyclic
fixtures. Randomize jobs and interleave widths. Retain all seven timed values.
"""
import gc
from itertools import combinations, product
import json
from math import log2
from pathlib import Path
from random import Random
from statistics import median
import sys
from time import process_time_ns

TASKS = "ABCDEFGH"
WIDTHS = (2, 4, 12, 48)
CAL = (1693, 3557, 7079, 14197, 28279, 56569)
TEST = (2371, 5051, 10103, 20117, 35153, 48017)
REPS = 7


def key(s, n, w):
    return f"{s}/{n}/{w}"


def collect(loads, seed):
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root / "lean45/order"), str(root / "lean45/minimum"), str(root / "design")]
    from trial import adapter

    rng = Random(seed)
    jobs = list(product(TASKS, loads))
    rng.shuffle(jobs)
    samples = {}
    enabled = gc.isenabled()
    gc.disable()
    try:
        for s, n in jobs:
            lib = adapter(s)
            fn, k, *_ = lib.TASKS[s]
            data, expected = lib.fixture(s, n)
            for w in WIDTHS:
                if fn(data, w) != expected:
                    raise ValueError("warmup mismatch")
                samples[key(s, n, w)] = []
            for _ in range(REPS):
                for w in rng.sample(WIDTHS, len(WIDTHS)):
                    start = process_time_ns()
                    outputs = [fn(data, w) for _ in range(k)]
                    ns = process_time_ns() - start
                    if ns <= 0 or any(v != expected for v in outputs):
                        raise ValueError("invalid CPU time or output")
                    samples[key(s, n, w)].append(ns)
                    del outputs
    finally:
        if enabled:
            gc.enable()
    return samples


def medians(samples, loads):
    if set(samples) != {key(*p) for p in product(TASKS, loads, WIDTHS)}:
        raise ValueError("incomplete or unexpected sample grid")
    for row in samples.values():
        if len(row) != REPS or any(type(t) is not int or t <= 0 for t in row):
            raise ValueError("expected seven positive integer durations")
    return {k: median(v) for k, v in samples.items()}


def line(values):
    """Theil-Sen trend for ns/record against log2(count), allowing merge costs."""
    points = [(log2(n), t / n) for n, t in zip(CAL, values, strict=True)]
    slope = median((v-y)/(u-x) for (x, y), (u, v) in combinations(points, 2))
    offset = median(y - slope*x for x, y in points)
    return lambda n: n * (offset + slope * log2(n))


def forecast(calibration):
    """Fit paired level and change together, then reconstruct both durations.
    A constant comparison uses the calibration median per workload and width.
    The second comparison uses a fixed median ns/record for the same group.
    """
    times = medians(calibration, CAL)
    cpu, fixed, proportional = {}, {}, {}
    for s in TASKS:
        rows = {w: [times[key(s, n, w)] for n in CAL] for w in WIDTHS}
        fast, wide = line(rows[2]), line(rows[48])
        pairs = list(zip(rows[4], rows[12], strict=True))
        level = line([(a+b)/2 for a, b in pairs])
        change = line([b-a for a, b in pairs])
        for n in TEST:
            values = (fast(n), level(n)-change(n)/2, level(n)+change(n)/2, wide(n))
            for w, t in zip(WIDTHS, values, strict=True):
                idx = key(s, n, w)
                cpu[idx] = max(1, round(t))
                fixed[idx] = round(median(rows[w]))
                proportional[idx] = round(n * median(v/m for m, v in zip(CAL, rows[w], strict=True)))
    return dict(python=sys.version, calibration=calibration, cpu_ns=cpu,
                fixed_ns=fixed, proportional_ns=proportional)


def hit(pred, actual):
    # Includes both signs. A zero actual change requires an exact zero estimate.
    return 5 * abs(pred - actual) <= abs(actual)


def summary(flags):
    n, hits = len(flags), sum(flags)
    return dict(n=n, hits=hits, rate=hits/n, passed=5*hits > 4*n)


def sign(x):
    return (x > 0) - (x < 0)


def compare(pred, actual, tasks):
    absolute, changes, directions = [], [], []
    for s, n in product(tasks, TEST):
        for w in WIDTHS:
            i = key(s, n, w)
            absolute.append(hit(pred[i], actual[i]))
        left, right = key(s, n, 4), key(s, n, 12)
        delta, truth = pred[right]-pred[left], actual[right]-actual[left]
        changes.append(hit(delta, truth))
        directions.append(sign(delta) == sign(truth))
    return dict(absolute=summary(absolute), change=summary(changes), direction=summary(directions))


def score(predicted, measured):
    """Signed change is CPU(12) minus CPU(4). Score all 48 pairs, even tiny changes."""
    if predicted != forecast(predicted["calibration"]) or measured["python"] != predicted["python"]:
        raise ValueError("forecast replay or Python version mismatch")
    actual = medians(measured["samples"], TEST)
    cpu = predicted["cpu_ns"]
    return dict(**compare(cpu, actual, TASKS),
                per_workload={s: compare(cpu, actual, s) for s in TASKS},
                fixed=compare(predicted["fixed_ns"], actual, TASKS),
                proportional=compare(predicted["proportional_ns"], actual, TASKS),
                always_faster=summary([actual[key(s,n,12)] < actual[key(s,n,4)]
                                       for s, n in product(TASKS, TEST)]))


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["forecast"]:
        out = forecast(collect(CAL, 8601))
    elif args == ["observe"]:
        out = dict(python=sys.version, samples=collect(TEST, 8602))
    elif len(args) == 3 and args[0] == "score":
        out = score(*(json.loads(Path(name).read_text()) for name in args[1:]))
    else:
        raise SystemExit("forecast | observe | score PREDICTED MEASURED")
    print(json.dumps(out, separators=(",", ":")))
