"""Select methods across products without scoring the holdout."""
import csv
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

import adaptive as prev
from adaptive import digest, require, hit, gain, nearest, distance

NEW = {"grid": ("cells", 2304), "cores": ("numCore", 3456)}
NAMES = (*prev.APPS, *NEW)
METHODS = (*prev.MODELS, "log_trees")
RUNS = 10


def table(folder, name):
    if name in prev.APPS:
        sha, rows = prev.read_table(folder, name)
        return sha, rows, dict.fromkeys(rows, "")
    field, n = NEW[name]
    raw = (Path(folder)/(name+".csv")).read_bytes()
    header, *records = csv.reader(raw.decode().splitlines())
    require(header[-1] == "performance" and len(records) == n)
    j = header.index(field)
    x = [list(map(float, r[:-1])) for r in records]
    levels = [sorted(set(c))[1:] for c in zip(*x, strict=True)]
    keys = ["".join("1" if v >= t else "0" for v, cuts in zip(row, levels, strict=True)
                    for t in cuts) for row in x]
    rows = {k: r[-1] for k, r in zip(keys, records, strict=True)}
    require(len(rows) == n)
    return sha256(raw).hexdigest(), rows, {k: r[j] for k, r in zip(keys, x, strict=True)}


def split(name, groups, seed):
    if name in prev.APPS:
        test, valid, cal, start, pool = prev.split(name, list(groups), seed)
        return test, start[:12], start[12:]+pool[:24]+valid+cal
    keys = sorted(groups, key=lambda k: digest(["study32", name, k]))
    n = len(keys)//5
    test, rest = keys[:n], keys[n:]
    labels = sorted(set(groups.values()))
    require(12 % len(labels) == 0)
    base = [k for g in labels for k in [x for x in rest if groups[x] == g][:12//len(labels)]]
    known = sorted(set(rest)-set(base), key=lambda k: digest(["train32", seed, name, k]))
    return test, base, known[:84]


def structure(train):
    import numpy as np
    x = np.array([list(k) for k in train], dtype=float)
    y = np.log(list(train.values()))
    means = x.mean(axis=0)
    xc, yc = x-means, y-y.mean()
    denom = (xc*xc).sum(axis=0)*(yc @ yc)
    r2 = ((xc.T @ yc)**2)/np.maximum(denom, 1e-15)
    dimensions = int(((means>0) & (means<1)).sum())
    general = [dimensions, float(y.std()), float(max(r2)), float(max(r2)/max(sum(r2), 1e-15))]
    seen = {}
    for i, j in combinations(range(x.shape[1]), 2):
        seen[i,j] = {k[i]+k[j] for k in train}

    def describe(k, root):
        changed = [i for i in range(len(k)) if k[i] != root[i]]
        missing = [k[i]+k[j] not in seen[i,j] for i,j in combinations(changed, 2)]
        return general + [len(changed), min(distance(k,s) for s in train),
                          sum(missing)/max(1,len(missing)), float(sum(r2[changed]))]
    return describe


def forecasts(train, targets, roots, sign):
    import numpy as np
    from sklearn.ensemble import ExtraTreesRegressor
    points = prev.predict(train, targets)
    keys = sorted(train)
    x, q = (np.array([list(k) for k in rows], dtype=float) for rows in (keys, targets))
    log = ExtraTreesRegressor(n_estimators=32, random_state=42, n_jobs=1)
    p = np.exp(log.fit(x, np.log([train[k] for k in keys])).predict(q))
    features = structure(train)
    out = {}
    for k, z in zip(targets, p, strict=True):
        values = [*points[k], float(z)]
        out[k] = dict(g=[gain(v, train[roots[k]], sign) for v in values],
                      x=features(k, roots[k]))
    return out


def prepare(name, rows, groups, seed):
    test, base, rest = split(name, groups, seed)
    require(len(set(base+rest)) == 96 and not set(test).intersection(base+rest))
    known = prev.observe(rows, base+rest)
    roots = {k: nearest(k, [r for r in base if groups[k] == groups[r]]) for k in rest+test}
    sign = 1 if name == "rise8" else -1
    calibration = {}
    for i in range(4):
        held = rest[i::4]
        fit = {k:v for k,v in known.items() if k not in held}
        cal = forecasts(fit, held, roots, sign)
        for k in held:
            cal[k]["truth"] = gain(known[k], known[roots[k]], sign)
        calibration.update(cal)
    return calibration, forecasts(known, test, roots, sign), roots


def select(donors, targets, fields):
    from sklearn.ensemble import ExtraTreesRegressor
    import numpy as np
    valid = [r for r in donors if r["truth"] >= .05]
    require(len(valid) > 0)
    def features(row):
        return [v for f in fields for v in row[f]]
    outcome = [[int(hit(p, row["truth"])) for p in row["g"]] for row in valid]
    estimator = ExtraTreesRegressor(n_estimators=48, random_state=32,
                                    min_samples_leaf=8, n_jobs=1)
    estimator.fit([features(row) for row in valid], outcome)
    scores = estimator.predict([features(row) for row in targets.values()])
    return {k: int(np.argmax(s)) for k,s in zip(targets, scores, strict=True)}


def local(cal):
    def loss(i):
        return (-sum(hit(r["g"][i], r["truth"]) for r in cal),
                sum(abs(r["g"][i]-r["truth"]) for r in cal))
    return min(range(len(METHODS)), key=loss)


def transfer(name, prepared):
    calibration, targets, roots = prepared[name]
    donors = [r for n in prev.APPS if n != name for r in prepared[n][0].values()]
    simple = local(list(calibration.values()))
    combined = select(donors, {**calibration, **targets}, "xg")
    structure_only = select(donors, targets, "x")
    output_only = select(donors, targets, "g")
    errors = [r["truth"]-r["g"][combined[k]] for k, r in calibration.items()]
    result = {}
    for key, item in targets.items():
        p = item["g"][combined[key]]
        # Fraction of past held-out residuals for which this proposal reaches 5%.
        count = sum(p+e >= .05 for e in errors)
        result[key] = [roots[key], item["g"], simple, structure_only[key],
                       output_only[key], combined[key], count]
    return result


def freeze(folder, out):
    tables = {n:table(folder, n) for n in NAMES}
    hashes = {n:dict(source=sha, trials=[]) for n,(sha,_,_) in tables.items()}
    for i in range(RUNS):
        prepared = {n:prepare(n, rows, groups, i) for n,(_,rows,groups) in tables.items()}
        for name in NAMES:
            trial = transfer(name, prepared)
            hashes[name]["trials"].append(digest(trial))
            with (Path(out)/f"{name}-{i}.json").open("x", encoding="utf-8") as dest:
                dest.write(json.dumps(trial))
    return hashes
