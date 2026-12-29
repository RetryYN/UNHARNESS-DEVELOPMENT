"""One extra measurement for a time contrast. No search on evaluation data."""
from collections import Counter
from itertools import product
from math import log2
import random
from statistics import median

import blind40 as trial
from contrast40 import merge_source
from doc36 import count
from math38 import recommend
from score40 import measure_pair, verdict

LOADS = (131, 277, 487, 821, 1337, 1879, 2647, 3463)
BASE = 4
EXTRA = (5, 7, 8, 10, 16)
TARGETS = (6, 12, 24, 48, 96, 128)
TRAIN = list(product(LOADS, (BASE, *EXTRA)))
TEST = list(product(LOADS, (BASE, *TARGETS)))
METHODS = ("near", "double", "separated", "structural")


def difference(n, width, logarithmic=False):
    def work(b):
        k = count(n,b)
        return log2(k) if logarithmic else k
    return work(BASE)-work(width)


def select(n, pool=EXTRA, logarithmic=False):
    # Equal independent variance of the two measured times. No duration needed.
    ranked = [(abs(difference(n,b,logarithmic)), -b) for b in pool]
    if not ranked or max(ranked)[0] == 0:
        return None
    return -max(ranked)[1]


def forecast(n, method, merge, samples):
    if method not in METHODS:
        raise ValueError("unknown prediction rule")
    log = method=="structural" and merge
    b = {"near":5, "double":8}.get(method, select(n,EXTRA,log))
    if b is None or not difference(n,b,log):
        return {"probe":None, "times":None, "plan":None}
    y0,y1 = (median(samples[trial.encode((n,i))]) for i in (BASE,b))
    q = (y0-y1)/difference(n,b,log)
    t = {i:round(y0-q*difference(n,i,log),4) for i in (BASE,*TARGETS)}
    return dict(probe=b, times=t, plan=recommend(t) if min(t.values())>0 else None)


def predict(raw):
    out = {}
    for s,r in raw.items():
        merge = merge_source(r["source"])
        rule = trial.extract(r["text"],r["source"])
        preds = {m:{n:forecast(n,m,merge,r["samples"]) for n in LOADS} for m in METHODS}
        out[s] = dict(rule=rule,merge=merge,predictions=preds)
    return out


def evaluate(plans, obs, method, ids):
    tally = Counter()
    deviations = []
    for s in ids:
        valid = plans[s]["rule"]["selected"] == obs[s]["correct"]
        actual = trial.values(obs[s]["samples"],TEST)
        for n in LOADS:
            block = plans[s]["predictions"][method][str(n)]
            truth = {b:actual[n,b] for b in (BASE,*TARGETS)}
            tally["loads"] += 1
            tally["possible"] += recommend(truth) is not None
            times = {int(i):x for i,x in (block["times"] or {}).items()}
            if not valid or not times or min(times.values()) <= 0:
                tally["held"] += 1
            else:
                if block["plan"] != recommend(times):
                    raise ValueError("changed decision")
                tally[verdict(block["plan"],truth)] += 1
            for i in TARGETS:
                tally["n"] += 1
                gain = (truth[BASE]-truth[i])/truth[BASE]
                tally["improved"] += gain >= .05
                if not times or times[i]<=0:
                    tally["invalid"] += 1
                    continue
                r = measure_pair(times[BASE],times[i],truth[BASE],truth[i])
                tally["same"] += r["same"]
                if r["improved"]:
                    deviations.append(r["error"])
                    tally["within20"] += r["error"]<=.20
    return dict(tally, valid_improved=len(deviations),
                median_pct=round(100*median(deviations),3) if deviations else None)


def score(plans, obs):
    if set(plans) != set(obs) or set(obs)!=set("ABCDEF"):
        raise ValueError("missing system")
    return {ids:{m:evaluate(plans,obs,m,ids) for m in METHODS}
            for ids in ("ABCD","EF","ABCDEF",*sorted(plans))}


def run(calibrate):
    import runner40
    import tasks40
    details = {d["id"]:d for d in runner40.cases()+tasks40.cases()}
    samples = {s:{} for s in sorted(details)}
    jobs = list(product(sorted(details), TRAIN if calibrate else TEST))
    random.Random(40201 if calibrate else 40202).shuffle(jobs)
    for s,p in jobs:
        lib = runner40 if s in "ABCD" else tasks40
        result = lib.measure(s,*p,trial.REPS)
        if len(result)!=trial.REPS or any(type(v) is not int or v<=0 for v in result):
            raise ValueError("invalid samples")
        samples[s][trial.encode(p)] = result
    def get(d):
        if calibrate:
            return {key:d[key] for key in ("text","source")}
        return {"correct":[d["count"],d["batch"]]}
    return {s:dict(samples=t,**get(details[s])) for s,t in samples.items()}
