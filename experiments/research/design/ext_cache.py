"""Forecast the effect of increasing LRU capacity using only a past prefix."""
from collections import Counter
from hashlib import sha256
from itertools import islice
from pathlib import Path

FILES = ("plain", "csv")
BASES = (128, 512, 2048, 8192)
SIZES = sorted({base * f for base in BASES for f in (1, 2, 4)} | {b//2 for b in BASES})
HALF = 55000
WINDOW = 11000
METHODS = ("unchanged", "local", "stack")


def read_keys(path, dataset, n):
    with Path(path).open("rt", encoding="utf-8") as f:
        head = f.readline()
        csv = dataset == "csv" and head.startswith("#")
        if not csv:
            f.seek(0)
        # The next-access field is never used.
        keys = [int(row.split(",")[1] if csv else row) for row in islice(f, n)]
    if len(keys) != n:
        raise ValueError("incomplete trace")
    return keys


def digest(keys):
    return sha256("".join(f"{k}\n" for k in keys).encode()).hexdigest()


def reuse(keys):
    """Fenwick counts of distinct last occurrences. Cold references have distance -1."""
    tree = [0]*(len(keys)+1)
    last = {}
    hist = Counter()
    def update(i, delta):
        while i < len(tree):
            tree[i] += delta
            i += i & -i
    for i, key in enumerate(keys, 1):
        if key in last:
            pos = last[key]
            newer = len(last)
            while pos:
                newer -= tree[pos]
                pos -= pos & -pos
            hist[newer] += 1
            update(last[key], -1)
        else:
            hist[-1] += 1
        update(i, 1)
        last[key] = i
    return hist


def counts(hist, sizes):
    return {c: hist[-1] + sum(freq for d, freq in hist.items() if d >= c)
            for c in sizes}


def change(misses, base, k):
    # A local slope in log2(capacity) stops when the miss count reaches zero.
    return dict(unchanged=0,
                local=min(misses[base], (misses[base//2]-misses[base])*k),
                stack=misses[base]-misses[base*(2**k)])


def forecast(keys):
    if len(keys) != HALF:
        raise ValueError("forecast needs only the fixed prefix")
    hist = reuse(keys)
    m = counts(hist, SIZES)
    return dict(sha256=digest(keys), cold=hist[-1], misses={str(c):m[c] for c in SIZES},
                forecasts=[dict(base=b, target=b*(2**k), reduction=change(m, b, k))
                           for b in BASES for k in (1, 2)])


def prepare(paths):
    return {ds: forecast(read_keys(path, ds, HALF))
            for ds, path in zip(FILES, paths, strict=True)}
