"""Fit small nonnegative cost expressions on an extracted partition."""
from itertools import combinations
from math import log2
from statistics import mean

from doc36 import count


def features(n, b):
    if n <= 0:
        raise ValueError("positive workload required")
    k = count(n, b)
    q, r = divmod(n,b)
    # Sum of per-batch work, including the shorter last batch.
    return dict(one=1, n=n, calls=k, smooth=n/b,
                logwork=q*b*log2(b) + r*log2(max(1,r)),
                quadratic=q*b*b + r*r,
                logcall=q*log2(1+b) + log2(1+r),
                prefix=b*k*(k-1)//2, padded=k*b)


def expressions():
    names = list(features(1, 1))[1:]
    for size in (1,2,3):
        for keys in combinations(names, size):
            yield ("one", *keys)


def design_rank(points, labels=("one","n","calls")):
    import numpy as np
    return int(np.linalg.matrix_rank([[features(*p)[k] for k in labels] for p in points]))


def identified(points, before, after):
    """Is the requested time difference estimable in the three-term model?"""
    import numpy as np
    rows = [[features(*p)[k] for k in ("one","n","calls")] for p in [*points,before,after]]
    contrast = np.subtract(rows[-2], rows[-1])
    return bool(np.linalg.matrix_rank([*rows[:-2], contrast]) == design_rank(points))


def fit(data, labels):
    import numpy as np
    from scipy.optimize import nnls
    if not data or min(data.values()) <= 0:
        raise ValueError("positive observations required")
    y = np.array(list(data.values()), dtype=float)
    x = np.array([[features(*p)[k] for k in labels] for p in data], dtype=float)
    # Minimize the sum of squared relative residuals. Normalize the columns first.
    a = x/y[:,None]
    norms = np.linalg.norm(a, axis=0)
    norms[norms == 0] = 1
    w, _ = nnls(a/norms, np.ones(len(y)))
    return {label:float(value) for label,value in zip(labels, w/norms, strict=True)}


def predict(formula, point):
    f = features(*point)
    return sum(f[name]*weight for name,weight in formula.items())


def errors(formula, observations):
    return [abs(predict(formula,p)/v-1) for p,v in observations.items()]


def compete(initial):
    workloads = sorted({n for n,_ in initial})
    if len(workloads) < 2:
        raise ValueError("need separate input sizes")
    models = []
    for labels in expressions():
        deviations = []
        for n in workloads:
            train = {k:v for k,v in initial.items() if k[0] != n}
            check = {k:v for k,v in initial.items() if k[0] == n}
            deviations.extend(errors(fit(train, labels), check))
        models.append(dict(terms=labels, cv=mean(deviations), formula=fit(initial, labels)))
    return sorted(models, key=lambda m:m["cv"]+.002*len(m["terms"]))


def challenge(models, pool, budget):
    # Maximize disagreement at four distinct loads, prior to reading probe times.
    def spread(p):
        v = [predict(m["formula"], p) for m in models[:10]]
        return (max(v)-min(v))/max(1,mean(v))
    rank = sorted(pool, key=lambda p:(-spread(p), p))
    chosen = []
    for p in rank:
        if all(p[0] != c[0] for c in chosen):
            chosen.append(p)
        if len(chosen) == budget:
            return chosen
    raise ValueError("too few distinct probe loads")


def revise(initial, models, probes):
    if set(initial) & set(probes) or not probes:
        raise ValueError("independent probes required")
    trials = []
    for m in models:
        dev = errors(m["formula"], probes)
        loss = .5*m["cv"]+.5*mean(dev)+.002*len(m["terms"])
        trials.append((max(dev) > .20, loss, m["terms"], max(dev)))
    failed, _, terms, worst = min(trials)
    formula = fit({**initial, **probes}, terms)
    return dict(terms=terms, worst=worst, failed=failed, formula=formula,
                before_max=max(errors(models[0]["formula"], probes)),
                rejected=sum(t[0] for t in trials))


def agree(doc, code):
    if doc and code and tuple(doc) != tuple(code):
        return None
    return doc or code


def recommend(durations, base=4, target=.20):
    return min((b for b,v in durations.items()
                if b>base and v <= (1-target)*durations[base]), default=None)
