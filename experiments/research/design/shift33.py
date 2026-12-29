"""Preflight alarms for a cache expansion, before replaying the target window."""
from collections import OrderedDict
from itertools import product
from statistics import median

from ext_cache import FILES, digest, read_keys, reuse

SIZE, PILOT, TRAIN = 5000, 1000, 11
CAPS = (32, 128, 512)
POLICIES = ("LRU", "FIFO")


def windows(paths, sources):
    for name, path in zip(FILES, paths, strict=True):
        keys = read_keys(path, name, SIZE*TRAIN*2)
        if digest(keys) != sources[name]["sha256"]:
            raise ValueError("trace mismatch")
        yield name, [keys[i:i+SIZE] for i in range(0, len(keys), SIZE)]


def misses(keys, cap, policy, warmup):
    if policy not in POLICIES or cap < 1 or not 0 <= warmup < len(keys):
        raise ValueError("invalid conditions")
    count = 0
    live = OrderedDict()
    for i, key in enumerate(keys):
        if key in live:
            if policy == "LRU":
                live.move_to_end(key)
        else:
            count += i >= warmup
            if len(live) == cap:
                live.popitem(last=False)
            live[key] = None
    return count


def gains(keys, policy, warmup):
    series = [misses(keys, c, policy, warmup) for c in (*CAPS, 4*CAPS[-1])]
    if 0 in series[:-1]:
        raise ValueError("zero baseline")
    return [round((a-b)/a, 8) for a, b in zip(series, series[1:])]


def fingerprint(pilot):
    if len(pilot) != PILOT:
        raise ValueError("only an initial window is eligible")
    # Empirical CDF at powers of two. First uses are in the final tail.
    hist = reuse(pilot)
    return [sum(freq for d, freq in hist.items() if 0 <= d < 2**i) for i in range(11)]


def gap(a, b):
    return max(abs(x-y) for x, y in zip(a, b, strict=True))


def fit(windows):
    refs = [fingerprint(w[:PILOT]) for w in windows]
    loo = [min(gap(a, b) for j, b in enumerate(refs) if i != j) for i, a in enumerate(refs)]
    history = [gains(w, "LRU", PILOT) for w in windows]
    return dict(refs=refs, limit=sorted(loo)[9],
                gain=[median(vals) for vals in zip(*history, strict=True)])


def preflight(fitted, pilot, policy):
    features = fingerprint(pilot)
    nearest = min(gap(features, ref) for ref in fitted["refs"])
    early = gains(pilot, policy, 0)
    return dict(distance=nearest, novel=nearest > fitted["limit"], unseen=policy != "LRU",
                early=early, flip=[(p >= .05) != (e >= .05)
                                   for p, e in zip(fitted["gain"], early, strict=True)])


def prepare(paths, sources):
    models, pilots = {}, {}
    for name, chunks in windows(paths, sources):
        models[name] = fit(chunks[:TRAIN])
        pilots[name] = [w[:PILOT] for w in chunks[TRAIN:]]
    predictions = {}
    for src, dst, policy in product(FILES, FILES, POLICIES):
        key = f"{src}/{dst}/{policy}"
        predictions[key] = [preflight(models[src], p, policy) for p in pilots[dst]]
    return dict(models=models, predictions=predictions)


def measure(paths, sources):
    return {f"{dst}/{policy}": [gains(w, policy, PILOT) for w in chunks[TRAIN:]]
            for dst, chunks in windows(paths, sources) for policy in POLICIES}
