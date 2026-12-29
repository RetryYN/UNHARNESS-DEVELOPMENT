"""Post-study hypothesis: model loop work explicitly on unused target configurations."""
import json
from math import log
from pathlib import Path

from selection32 import NEW, METHODS, RUNS, prev, split, table, nearest, digest, require, forecasts, gain, hit

IDS = (*METHODS, "steps", "step_pairs")


def untouched(name, groups):
    used = set()
    for i in range(RUNS):
        for keys in split(name, groups, i):
            used.update(keys)
    return sorted(set(groups)-used)


def terms(name, k, block):
    # Both tables store the two smoothing counts in the last 12 cumulative bits.
    pre, post = k[-6:].count("1"), k[-12:-6].count("1")
    total = pre + post
    require(1 <= total <= 12)
    layout = k[:6 if name == "grid" else 9]
    algo = [int(v) for v in layout]
    levels = range(50,56) if name == "grid" else (64,256,1024,4096)
    size = [int(block == v) for v in levels]
    require(sum(size) == 1)
    shape = [log(total/6), (total-6)/6, (pre-post)/6, int(pre == 0), int(post == 0)]
    return algo, size, shape


def columns(name, k, block, interaction):
    a, b, x = terms(name, k, block)
    if not interaction:
        return a+b+x
    return (a+b+x+[a[i]*a[j] for i in range(len(a)) for j in range(i)]
            +[u*v for u in a for v in x]+[u*v for u in a for v in b])


def augmented(name, fit, targets, roots, groups):
    import numpy as np
    from sklearn.linear_model import Ridge
    original = forecasts(fit, targets, roots, -1)
    out = {k:v["g"] for k,v in original.items()}
    keys = sorted(fit)
    y = np.log([fit[k] for k in keys])
    for interaction in (False, True):
        x, q = (np.array([columns(name, k, groups[k], interaction) for k in s])
                for s in (keys, targets))
        p = np.exp(Ridge(alpha=.1).fit(x, y).predict(q))
        for k,v in zip(targets, p, strict=True):
            out[k].append(float(gain(v, fit[roots[k]], -1)))
    return out


def experiment(name, known, groups, targets, seed):
    _, base, rest = split(name, groups, seed)
    require(set(known) == set(base+rest) and not set(known).intersection(targets))
    roots = {k:nearest(k, [b for b in base if groups[b] == groups[k]]) for k in targets+rest}
    check = {}
    for i in range(4):
        held = rest[i::4]
        check.update(augmented(name, {k:v for k,v in known.items() if k not in held},
                               held, roots, groups))

    def loss(i):
        truth = {k:gain(known[k], known[roots[k]], -1) for k in check}
        return (-sum(hit(v[i], truth[k]) for k,v in check.items()),
                sum(abs(v[i]-truth[k]) for k,v in check.items()))
    chosen = [min(range(n), key=loss) for n in (len(METHODS), len(IDS))]
    guesses = augmented(name, known, targets, roots, groups)
    return dict(chosen=chosen, rows={k:[roots[k], v] for k,v in guesses.items()})


def freeze(folder, out):
    hashes = {}
    for name in NEW:
        sha, rows, groups = table(folder, name)
        targets = untouched(name, groups)
        hashes[name] = dict(source=sha, trials=[], n=len(targets))
        for i in range(RUNS):
            _, base, rest = split(name, groups, i)
            plan = experiment(name, prev.observe(rows, base+rest), groups, targets, i)
            hashes[name]["trials"].append(digest(plan))
            with (Path(out)/f"steps-{name}-{i}.json").open("x", encoding="utf-8") as dest:
                dest.write(json.dumps(plan))
    return hashes
