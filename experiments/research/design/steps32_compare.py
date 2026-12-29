"""Exploratory controlled comparisons using the same split, regressors and targets."""
import json
from pathlib import Path
from statistics import mean

from steps32 import RUNS, digest, gain, hit, prev, require, split, table, terms, untouched


def features(name, k, block, mode, pairs):
    a,b,steps = terms(name, k, block)
    pre,post = k[-6:].count("1"), k[-12:-6].count("1")
    axes = {"bits": list(map(int, k[-12:])), "numeric": [pre/6, post/6],
            "sum": [(pre+post-6)/6], "profile": steps}
    x = axes[mode]
    base = a+b+x
    if pairs:
        base += [a[i]*a[j] for i in range(len(a)) for j in range(i)]
        base += [u*v for u in a for v in x]+[u*v for u in a for v in b]
    return base


def compare(folder, work, name):
    import numpy as np
    from sklearn.linear_model import Ridge
    lock = json.loads((Path(work)/"steps-lock.json").read_text())[name]
    sha, raw, groups = table(folder, name)
    require(sha == lock["source"])
    targets = untouched(name, groups)
    actual = prev.observe(raw, targets)
    observed = {}
    for i in range(RUNS):
        plan = json.loads((Path(work)/f"steps-{name}-{i}.json").read_text())
        require(digest(plan) == lock["trials"][i])
        _, base, rest = split(name, groups, i)
        training = sorted(base+rest)
        known = prev.observe(raw, training)
        y = np.array([known[k] for k in training])
        starts = [known[plan["rows"][k][0]] for k in targets]
        truth = [gain(actual[k], r, -1) for k,r in zip(targets, starts, strict=True)]
        for pairs in (False, True):
            for mode in ("bits","numeric","sum","profile"):
                x,q = (np.array([features(name,k,groups[k],mode,pairs) for k in rows])
                       for rows in (training,targets))
                for log in (False, True):
                    pred = Ridge(alpha=.1).fit(x, np.log(y) if log else y).predict(q)
                    if log:
                        pred = np.exp(pred)
                    g = [gain(float(p),r,-1) for p,r in zip(pred,starts,strict=True)]
                    if mode == "profile" and log:
                        require(g == [plan["rows"][k][1][5+int(pairs)] for k in targets])
                    label = f"{'log' if log else 'raw'}_{mode}{'_pairs' if pairs else ''}"
                    observed.setdefault(label, []).append(sum(hit(p,t) for p,t in zip(g,truth,strict=True)))
    return {k:dict(hits=v, average=mean(v)) for k,v in observed.items()}
