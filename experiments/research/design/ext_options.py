"""Synthetic benchmark: blind double-flip predictions from other configurations."""
import csv
from hashlib import sha256
from itertools import combinations
import json

SYSTEMS = {"rise8": (192, 8, 1), "fall10": (1024, 10, -1), "fall13": (1152, 13, -1)}
METHODS = ("addition", "linear", "pairs", "cart")


def require(ok):
    if not ok:
        raise ValueError("Unexpected data or changed forecast")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def parse(name, raw):
    n, m, _ = SYSTEMS[name]
    header, *rows = csv.reader(raw.splitlines())
    require(len(rows) == n and len(header) == m+1 and header[-1] == "PERF")
    require(all(len(row) == m+1 and set(row[:-1]) <= {"0", "1"} for row in rows))
    values = {"".join(r[:-1]):r[-1] for r in rows}
    require(len(values) == n)
    return values


def plan(name, keys):
    # Only configuration bits are used for the split and grouping.
    keys = list(keys)
    ranked = sorted(keys[2:], key=lambda k:digest([name, k]))
    test = ranked[:len(keys)//5]
    train = set(keys) - set(test)
    choices = {}
    for root in sorted(train, key=lambda k:digest(["base", name, k])):
        single = [root[:i]+str(1-int(bit))+root[i+1:] for i,bit in enumerate(root)]
        possible = {}
        for a,b in combinations(single, 2):
            if a not in train or b not in train:
                continue
            new = "".join(ai if ai != ri else bi for ai,bi,ri in zip(a, b, root))
            if new not in train:
                possible[new] = (a,b)
        choices[root] = possible
    unused = set(test)
    groups = []
    for minimum in (2, 1):
        for root, options in choices.items():
            eligible = {k: options[k] for k in sorted(unused & options.keys())}
            if len(eligible) >= minimum:
                groups.append((root, eligible))
                unused.difference_update(eligible)
    return train, groups, sorted(unused)


def forecast(train, groups):
    # Scientific packages are used only by this stand-alone comparison.
    import numpy as np
    from sklearn.tree import DecisionTreeRegressor
    keys = sorted(train)
    targets = [k for _, choices in groups for k in choices]
    require(not set(targets).intersection(train) and len(targets) == len(set(targets)))
    x, q = (np.array([list(k) for k in rows], dtype=float) for rows in (keys, targets))
    y = np.array([train[k] for k in keys])
    require(np.isfinite(y).all() and (y>0).all())
    def regression(pairwise):
        def features(z):
            cols = [np.ones(len(z)), *z.T]
            if pairwise:
                cols.extend(a*b for a,b in combinations(z.T, 2))
            return np.column_stack(cols)
        coef = np.linalg.lstsq(features(x), y, rcond=None)[0]
        return features(q) @ coef
    estimates = [train[a]+train[b]-train[base]
                 for base, options in groups for a,b in options.values()]
    cart = DecisionTreeRegressor(random_state=42).fit(x, y).predict(q)
    return {k: [round(float(v), 8) for v in row]
            for k,row in zip(targets,zip(estimates, regression(False), regression(True), cart), strict=True)}


def prepare(name, raw):
    values = parse(name, raw)
    train, groups, unused = plan(name, values.keys())
    # Held-out outcomes are not converted to numbers until scoring.
    pred = forecast({k:float(values[k]) for k in train}, groups)
    manifest = dict(sha256=sha256(raw.encode()).hexdigest(), n=len(values), train=len(train),
                    n_targets=len(pred), omitted=unused, n_groups=len(groups),
                    choices=sum(len(opts) >= 2 for _,opts in groups),
                    groups_hash=digest(groups), prediction_hash=digest(pred))
    return manifest, groups, pred
