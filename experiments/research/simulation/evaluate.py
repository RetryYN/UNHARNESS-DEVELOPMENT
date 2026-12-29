"""Score the forecasts made before opening the evaluation times."""
from collections import Counter
from fractions import Fraction
from itertools import combinations

import history56 as h
from cost import calls
from score import overlap, best_q, truth
from trial import BASE, OTHERS, TASKS


def limits(rows):
    out = Counter(shared=best_q(h.LOADS,rows))
    for w in OTHERS:
        per_call,per_item = [],[]
        for n,trials in zip(h.LOADS,rows,strict=True):
            k = calls(n,BASE)-calls(n,w)
            gains = [r[w][1] for r in trials if r[w][0]>=.05]
            out["n"] += len(gains)
            out["free"] += overlap(gains)
            per_item.extend(Fraction(g,n) for g in gains)
            if k>0:
                per_call.extend(Fraction(g,k) for g in gains)
            else:
                out["reverse"] += len(gains)
        out["by_width"] += overlap(per_call)
        out["by_item"] += overlap(per_item)
    return out


def evaluate():
    locked = h.read("locked")
    plans = h.plans(locked["points"],locked["extra"])
    if locked["digest"]!=h.digest(plans):
        raise ValueError("forecast differs from the premeasurement lock")
    runs = h.read("times")
    if len(runs)!=6 or any(set(r)!=set(h.ALL) or any(len(t)!=8 for t in r.values()) for r in runs):
        raise ValueError("incomplete trial")
    result = {}
    for s in h.ALL:
        rows = [[truth("cycle",r[s][j]) for r in runs] for j in range(8)]
        result[s] = dict(scores=h.summarize(plans[s],rows),limits=limits(rows))
    pooled = {key:sum((result[s]["scores"][key] for s in TASKS),Counter()) for key in plans["A"]}
    result[TASKS] = dict(scores=pooled,limits=sum((result[s]["limits"] for s in TASKS),Counter()))
    return result


def sensitivity(results):
    """After opening the results, vary which complete historical rounds were kept."""
    samples = h.old_samples()
    extra = h.read("locked")["extra"]
    samples.update({s:[r[s] for r in extra] for s in h.NEW})
    runs = h.read("times")
    actual = {s:[[truth("cycle",r[s][j]) for r in runs] for j in range(8)] for s in h.ALL}
    out = {}
    for size in range(1,6):
        checks = Counter()
        for subset in combinations(range(6),size):
            counts = {}
            for s in h.ALL:
                ref = h.profile([samples[s][j] for j in subset],8*size)
                pred = [{w:(rate,g*n) for w,(rate,g) in ref.items()} for n in h.LOADS]
                counts[s] = h.summarize({"a":pred},actual[s])["a"]
            counts[TASKS] = sum((counts[s] for s in TASKS),Counter())
            ok = {s:v["saved_hit"]+.03*v["improved"]>=results[s]["scores"]["48"]["saved_hit"]
                  for s,v in counts.items()}
            checks["subsets"] += 1
            checks["pooled"] += ok[TASKS]
            checks["sqlite"] += ok["I"]
            checks["stream"] += ok["J"]
            checks["all_ten"] += all(ok.values())
        out[8*size] = checks
    return out
