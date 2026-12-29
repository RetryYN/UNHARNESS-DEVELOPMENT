"""Independent load sweep. Contrast estimation and a sort/merge cost term."""
import ast
from collections import Counter
from itertools import combinations, product
from math import log2
from statistics import median

import blind40 as trial
import math38 as model
from score40 import measure_pair, verdict

CAL = (157, 641, 1987)
ARMS = {"wide": (1, 8, 32), "local": (4, 16, 64)}
LOADS = (109, 221, 449, 877, 1201, 1807, 2401, 3527)
WIDTHS = trial.WIDTHS
BASE = trial.BASE
TEST = list(product(LOADS, WIDTHS))
TRAIN = list(product(CAL, sum(ARMS.values(), ())))
BASIC = ("one", "n", "calls")
METHODS = ("fixed", "paired", "structural")


def merge_source(source):
    # Narrow signature for this trial. Not evidence of connectivity in general.
    calls = {x.func.id for x in ast.walk(ast.parse(source))
             if isinstance(x, ast.Call) and isinstance(x.func, ast.Name)}
    return {"sorted", "merge"} <= calls


def terms(point, extended):
    feat = model.features(*point)
    row = [feat[k] for k in BASIC]
    if extended:
        row += [feat["logwork"], feat["n"]*log2(feat["calls"])]
    return row


def structural(data, extended):
    import numpy as np
    from scipy.optimize import nnls
    if not extended:
        return list(model.fit(data, BASIC).values())
    x = np.array([terms(k, True) for k in data])
    y = np.array(list(data.values()))
    a = x / y[:,None]
    scale = np.linalg.norm(a, axis=0)
    scale[scale == 0] = 1.
    w, _ = nnls(a/scale, np.ones(len(y)))
    return (w/scale).tolist()


def slope(data):
    # Contrasts at the same load cancel a and p*n.
    estimates = []
    for (p,y),(q,z) in combinations(data.items(),2):
        if p[0] == q[0]:
            diff = terms(p,False)[2] - terms(q,False)[2]
            if diff:
                estimates.append((y-z)/diff)
    if not estimates:
        raise ValueError("no informative contrast")
    return max(0.,median(estimates))


def forecast(source, data):
    flag = merge_source(source)
    fixed = structural(data, False)
    estimate = structural(data, flag)
    q = slope(data)
    def dot(x, w):
        return sum(v*k for v,k in zip(x,w,strict=True))
    def pred(n,b):
        x = terms((n,b),False)
        base = terms((n,BASE),False)
        # Paired predicts a saving only. Use the same baseline as fixed.
        return [dot(x,fixed),dot(base,fixed)-q*(base[2]-x[2]),dot(terms((n,b),flag),estimate)]
    guesses = {trial.encode(p):[round(v,4) for v in pred(*p)] for p in TEST}
    if min(min(row) for row in guesses.values()) <= 0:
        raise ValueError("inadmissible prediction")
    return dict(merge=flag, fixed=fixed, paired=q, structural=estimate, predictions=guesses)


def predict(raw):
    return {arm:{s:forecast(row["source"],trial.values(row["samples"],product(CAL,bs)))
                 for s,row in raw.items()} for arm,bs in ARMS.items()}


def evaluate(plan, obs, index, loads=LOADS):
    counts = Counter()
    errors = []
    for s,entry in plan.items():
        expected = trial.values(obs[s],TEST)
        for n in loads:
            actual = {b:expected[n,b] for b in WIDTHS}
            guess = {b:entry["predictions"][trial.encode((n,b))][index] for b in WIDTHS}
            counts[verdict(model.recommend(guess),actual)] += 1
            counts["possible"] += model.recommend(actual) is not None
            counts["loads"] += 1
            for b in WIDTHS:
                if b == BASE:
                    continue
                r = measure_pair(guess[BASE],guess[b],actual[BASE],actual[b])
                counts["n"] += 1
                counts["same"] += r["same"]
                if r["improved"]:
                    errors.append(r["error"])
    return dict(counts, improved=len(errors), within20=sum(x<=.20 for x in errors),
                median_pct=round(100*median(errors),3) if errors else None)


def score(plans, obs):
    def table(plan, loads=LOADS):
        return {name:evaluate(plan,obs,i,loads) for i,name in enumerate(METHODS)}
    if set(plans) != set(ARMS) or any(set(plan)!=set(obs) for plan in plans.values()):
        raise ValueError("incomplete comparison")
    return {arm:dict(all=table(plan), systems={s:table({s:t}) for s,t in plan.items()},
                     larger=table(plan,[n for n in LOADS if n>max(CAL)]))
            for arm,plan in plans.items()}
