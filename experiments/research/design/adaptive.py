"""Replay measurement choices without exposing evaluation labels (research only)."""
import csv
import json
from hashlib import sha256
from math import ceil, isfinite
from pathlib import Path

from ext_options import SYSTEMS, digest, require

APPS = {**SYSTEMS, "fall17": (180, 17, -1), "fall39": (4553, 39, -1)}
MODELS = ("cart", "linear", "pairs", "trees")
POLICIES = ("random", "distance", "disagreement")
REPEATS = 10


def read_table(folder, name):
    raw = (Path(folder) / (name + ".csv")).read_bytes()
    n, m, _ = APPS[name]
    header, *rows = csv.reader(raw.decode().splitlines())
    require(len(rows) == n and len(header) == m+1 and header[-1] == "PERF")
    require(all(len(r) == m+1 and set(r[:-1]) <= {"0", "1"} for r in rows))
    values = {"".join(r[:-1]): r[-1] for r in rows}
    require(len(values) == n)
    return sha256(raw).hexdigest(), values


def split(name, keys, seed):
    """Same targets and references for all policies and repeats."""
    order = sorted(keys, key=lambda k: digest(["study26", name, k]))
    stop = len(keys)//5
    test, reference = order[:stop], order[stop:stop+12]
    sample = sorted(order[stop+12:], key=lambda k: digest(["budget", name, seed, k]))
    valid, cal, start, pool = sample[:24], sample[24:48], reference+sample[48:60], sample[60:]
    require(len(pool) >= 24 and len(set(test + valid + cal + start + pool)) == len(keys))
    return test, valid, cal, start, pool


def distance(x, y):
    return (int(x, 2) ^ int(y, 2)).bit_count()


def nearest(k, refs):
    return min(refs, key=lambda r: (distance(k, r), r))


def predict(known, queries):
    # Optional dependencies. For binary features the dot product on main
    # effects and all distinct two-way products is d + d*(d-1)/2.
    import numpy as np
    from sklearn.ensemble import ExtraTreesRegressor
    from sklearn.tree import DecisionTreeRegressor
    from sklearn.linear_model import Ridge

    keys = sorted(known)
    require(not set(keys).intersection(queries))
    x, q = (np.array([list(k) for k in rows], dtype=float) for rows in (keys, queries))
    y = np.array([known[k] for k in keys])
    cart = DecisionTreeRegressor(random_state=42).fit(x, y).predict(q)
    linear = Ridge(alpha=0.1).fit(x, y).predict(q)
    kernel = lambda m: (m*m + m)*0.5
    weights = np.linalg.solve(kernel(np.matmul(x, x.T)) + np.eye(len(x))*0.1, y-y.mean())
    pairs = y.mean() + np.matmul(kernel(np.matmul(q, x.T)), weights)
    trees = ExtraTreesRegressor(n_estimators=32, random_state=42, n_jobs=1).fit(x, y).predict(q)
    return {k: [round(float(v), 10) for v in row]
            for k, row in zip(queries, zip(cart, linear, pairs, trees), strict=True)}


def request(policy, known, pool, size=8):
    """Pick a new batch with no label access to the candidate pool."""
    require(0 < size <= len(pool) and not set(known).intersection(pool))
    if policy == "random":
        return pool[:size]
    if policy == "disagreement":
        votes = predict(known, pool)
        return sorted(pool, key=lambda k: -(max(votes[k])-min(votes[k])))[:size]
    require(policy == "distance")
    gaps = {k: min(distance(k, r) for r in known) for k in pool}
    chosen = []
    for _ in range(size):
        key = max(gaps, key=gaps.get)
        chosen.append(key)
        del gaps[key]
        for k in gaps:
            gaps[k] = min(gaps[k], distance(k, key))
    return chosen


def gain(y, base, sign):
    return round(sign*(y-base)/base, 10)


def hit(p, g):
    return g >= 0.05 and abs(p-g) <= 0.20*g + 1e-12


def choose(rows):
    """More hits on actual improvements, then smaller absolute gain errors."""
    def loss(i):
        return (-sum(hit(pred[i], g) for g, pred in rows),
                sum(abs(pred[i]-g) for g, pred in rows))
    return min(range(len(MODELS)), key=loss)


def radius(errors):
    rank = ceil(0.9*(len(errors)+1))
    require(1 <= rank <= len(errors))
    return sorted(errors)[rank-1]


def decide(p, width):
    require(width >= 0 and isfinite(p) and isfinite(width))
    lo, hi = p-width, p+width
    if lo >= .05 and width <= 0.2*lo:
        return "quote"
    if lo >= .05:
        return "direction"
    if hi < .05:
        return "skip"
    return "measure"


def observe(table, keys):
    values = {k: float(table[k]) for k in keys}
    require(all(isfinite(v) and v > 0 for v in values.values()))
    return values


def trial(name, parts, table, policy):
    test, valid, cal, start, pool = parts
    sign = APPS[name][2]
    known = observe(table, start)
    batches = []
    for _ in range(3):
        batch = request(policy, known, pool)
        batches.append(batch)
        known.update(observe(table, batch))
        pool = [k for k in pool if k not in known]
    require(len(known) == 48)
    check = observe(table, valid)
    base = {k: nearest(k, start[:12]) for k in test+valid+cal}

    def gains(k, predictions):
        return [gain(y, known[base[k]], sign) for y in predictions[k]]

    estimates = predict(known, valid)
    selected = choose([(gain(check[k], known[base[k]], sign), gains(k, estimates)) for k in valid])
    known.update(check)
    predictions = predict(known, cal+test)
    calibration = observe(table, cal)
    width = radius([abs(gains(k, predictions)[selected]-gain(calibration[k], known[base[k]], sign))
                    for k in cal])
    rows = {}
    for k in test:
        p = gains(k, predictions)
        rows[k] = [base[k], p, decide(p[selected], width)]
    known.update(calibration)
    require(len(known) == 96 and not set(test).intersection(known))
    full = predict(known, test)
    for k in test:
        rows[k].append(gains(k, full))
    return dict(batches=batches, model=MODELS[selected], radius=width, rows=rows)


def run(name, values, seed):
    parts = split(name, list(values), seed)
    test = set(parts[0])
    available = {k: v for k, v in values.items() if k not in test}
    return {policy: trial(name, parts, available, policy) for policy in POLICIES}


def frozen(folder, scratch):
    manifest = {}
    for name in APPS:
        sha, values = read_table(folder, name)
        hashes = []
        for seed in range(REPEATS):
            records = run(name, values, seed)
            hashes.append(digest(records))
            with (Path(scratch)/f"{name}-{seed}.json").open("x", encoding="utf-8") as dest:
                dest.write(json.dumps(records))
        manifest[name] = dict(input=sha, plans=hashes)
    return manifest
